"""Lossless local review transport. Only the in-memory index authorizes reads."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Iterator, Mapping

from .config import ProviderConfig
from .panel_isolation import read_only_cli_flags
from .schemas import SchemaValidationError


class SplitError(SchemaValidationError):
    """An incomplete review must wait for a capable seat or intact evidence."""


def local_lineup(providers: Mapping[str, ProviderConfig], lineup: tuple[str, ...]) -> tuple[str, ...]:
    def capable(provider: ProviderConfig | None) -> bool:
        if not provider or provider.type != "cli" or not provider.command or provider.prompt_via != "stdin":
            return False
        exe, *args = provider.command
        name = PureWindowsPath(exe).name.lower()
        # Match the actual launcher rewritten by _dispatch_provider, never a role alias.
        if name in ("codex", "codex.exe", "codex.cmd", "codex.ps1"):
            return args[:1] == ["exec"] and read_only_cli_flags(exe) == ["--sandbox", "read-only"]
        if name in ("claude", "claude.exe", "claude.cmd", "claude.ps1"):
            return (("-p" in args or "--print" in args)
                    and read_only_cli_flags(exe) == ["--permission-mode", "plan"])
        return False

    seats = tuple(s for s in lineup if capable(providers.get(s.partition(":")[0])))
    if not seats:
        raise SplitError("审核材料过大，缺少支持本地只读分片的审核席位 (manual split)")
    return seats


def _sections(text: str, artifacts: Mapping[str, str]) -> Iterator[tuple[str, str]]:
    """Cut the original serialization at artifact and Git file boundaries."""
    cursor = text.index(',"artifacts":{') + len(',"artifacts":{')
    yield "metadata", text[:cursor]
    for index, (key, value) in enumerate(artifacts.items()):
        prefix = ("," if index else "") + json.dumps(key, ensure_ascii=False) + ':"'
        for fragment in re.split(r"(?m)\n(?=diff --git )", value):
            section = prefix + json.dumps(fragment, ensure_ascii=False)[1:-1]
            cursor += len(section)
            suffix = '"' if text[cursor] == '"' else r"\n"
            if not text.startswith(section + suffix, cursor - len(section)):
                raise ValueError("审核材料与证据不一致")
            yield key, section + suffix
            cursor += len(suffix)
            prefix = ""
    yield "metadata", text[cursor:]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _create_review_dir(root: Path) -> Path:
    base = root.resolve()
    if os.name != "nt":
        return Path(tempfile.mkdtemp(prefix="review-", dir=base))
    # Windows Python 3.12+ tempfile.mkdtemp(..., 0o700) sets a protected DACL
    # that strips inherited parent ACEs (e.g. CodexSandboxUsers), blocking
    # read-only sandboxed reviewers. Path.mkdir(exist_ok=False) uses atomic
    # CreateDirectoryW and inherits the run directory's exact NTFS ACL.
    for _ in range(16):
        candidate = base / f"review-{secrets.token_hex(8)}"
        try:
            candidate.mkdir(exist_ok=False)
            return candidate
        except FileExistsError:
            continue
    raise OSError("unable to allocate unique review directory")


@dataclass(frozen=True)
class ReviewParts:
    manifest: Path
    index: bytes
    proof: str

    @classmethod
    def create(cls, root: Path, text: str, artifacts: Mapping[str, str]) -> ReviewParts:
        data = text.encode()
        try:
            directory = _create_review_dir(root)
            (directory / "full.json").write_bytes(data)
            parts = []
            for source, section in _sections(text, artifacts):
                for offset in range(0, len(section), 16000):
                    chunk = section[offset:offset + 16000].encode()
                    name = f"{len(parts):06}.txt"
                    (directory / name).write_bytes(chunk)
                    parts.append(dict(name=name, source=source, size=len(chunk), sha256=_digest(chunk)))
            index = json.dumps(dict(sha256=_digest(data), size=len(data), parts=parts)).encode()
            manifest = directory / "manifest.json"
            manifest.write_bytes(index)
            return cls(manifest, index, _digest(b"review:" + data))
        except (OSError, ValueError) as exc:
            raise SplitError("无法保存完整审核材料") from exc

    def prompt(self, limit: int) -> str:
        prompt = (f"请通过本地只读工具读取 {json.dumps(str(self.manifest), ensure_ascii=False)}。"
                  "按 parts 顺序逐片核对 size 和 sha256，拼接原始字节，核对整体摘要，"
                  "解析为完整 UTF-8 JSON 并审核所有文件。无法完整读取时停止，不得给出结论。"
                  "在返回的 JSON summary 末尾附上 SHA256(b'review:' + 拼接的原始字节) 的小写十六进制值。")
        if len(prompt) > limit:
            raise SplitError("审核入口容量不足 (manual split)")
        return prompt

    def verify(self, summary: str | None = None) -> None:
        if summary is not None and self.proof not in summary:
            raise SplitError("审核者未提供完整分片读取校验值")
        directory = self.manifest.parent
        invalid = SplitError("审核材料缺失、越界或校验失败")

        def read(path: Path, size: int) -> bytes:
            info = path.lstat()
            if (path.resolve(strict=True) != path or path.parent != directory
                    or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != size):
                raise invalid
            with path.open("rb") as stream:
                return stream.read(size + 1)

        try:
            if read(self.manifest, len(self.index)) != self.index:
                raise invalid
            index = json.loads(self.index)
            full = read(directory / "full.json", index["size"])
            if _digest(full) != index["sha256"]:
                raise invalid
            offset = 0
            for part in index["parts"]:
                data = read(directory / part["name"], part["size"])
                if _digest(data) != part["sha256"] or not full.startswith(data, offset):
                    raise invalid
                offset += len(data)
            if offset != len(full):
                raise invalid
        except (OSError, RuntimeError) as exc:
            raise invalid from exc
