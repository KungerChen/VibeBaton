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
from .panel_isolation import panel_read_only_provider, read_only_cli_flags
from .schemas import SchemaValidationError


class SplitError(SchemaValidationError):
    """An incomplete review must wait for a capable seat or intact evidence."""


def local_lineup(providers: Mapping[str, ProviderConfig], lineup: tuple[str, ...]) -> tuple[str, ...]:
    def capable(provider: ProviderConfig | None) -> bool:
        if not provider or provider.type != "cli" or not provider.command:
            return False
        flags = read_only_cli_flags(provider.command[0])
        if not flags:
            return False
        rewritten = panel_read_only_provider(provider, flags)
        if rewritten.prompt_via != "stdin" or not rewritten.command:
            return False
        exe, *args = rewritten.command
        name = PureWindowsPath(exe).name.lower()
        # Match the rewritten read-only launcher produced by _dispatch_provider.
        if name in ("codex", "codex.exe", "codex.cmd", "codex.ps1"):
            return args[:3] == ["exec", "--sandbox", "read-only"]
        if name in ("claude", "claude.exe", "claude.cmd", "claude.ps1"):
            return args[:2] == ["--permission-mode", "plan"] and ("-p" in args or "--print" in args)
        if name in ("agy", "agy.exe", "agy.cmd", "agy.ps1"):
            return (args[:3] == ["--mode", "plan", "--sandbox"]
                    and "--input-format" in args and "--output-format" in args)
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
            suffix = '"' if text[cursor:cursor + 1] == '"' else r"\n"
            if not text.startswith(section + suffix, cursor - len(section)):
                raise ValueError("审核材料与证据不一致")
            yield key, section + suffix
            cursor += len(suffix)
            prefix = ""
    yield "metadata", text[cursor:]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_receipt_object(raw_reply: str) -> dict:
    document = raw_reply.strip()
    if document.startswith("```"):
        opening, _, body = document.partition("\n")
        if opening.strip().lower() not in ("```", "```json") or not body.endswith("```"):
            raise SplitError("审核回复 JSON 围栏格式无效，无法校验 read_receipt")
        document = body[:-3]
    try:
        parsed = json.loads(document)
    except (ValueError, RecursionError) as exc:
        raise SplitError("审核回复不是合法 JSON，无法校验 read_receipt") from exc
    if not isinstance(parsed, dict):
        raise SplitError("审核回复必须为 JSON 对象")
    return parsed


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
    tokens: tuple[tuple[str, str], ...]

    @property
    def expected_receipt(self) -> list[str]:
        return [tok for pair in self.tokens for tok in pair]

    def redact(self, text: str) -> str:
        """Replace all per-part random markers before persisting replies or logs."""
        redacted = text
        for head, tail in self.tokens:
            redacted = redacted.replace(head, "[REDACTED_READ_RECEIPT]").replace(tail, "[REDACTED_READ_RECEIPT]")
        return redacted

    @classmethod
    def create(cls, root: Path, text: str, artifacts: Mapping[str, str]) -> ReviewParts:
        data = text.encode("utf-8")
        wrapped = "\n" not in text
        try:
            directory = _create_review_dir(root)
            (directory / "full.json").write_bytes(data)
            parts = []
            markers: list[tuple[str, str]] = []
            for source, section in _sections(text, artifacts):
                for offset in range(0, len(section), 16000):
                    raw_chunk = section[offset:offset + 16000]
                    raw_bytes = raw_chunk.encode("utf-8")
                    body = raw_chunk.replace(r"\n", "\\n\n") if wrapped else raw_chunk
                    restored = body.replace("\n", "") if wrapped else body
                    if restored.encode("utf-8") != raw_bytes:
                        raise ValueError("分片换行编码还原校验失败")
                    idx = len(parts)
                    head = f"VB-START-{idx:06}-{secrets.token_hex(6)}"
                    tail = f"VB-END-{idx:06}-{secrets.token_hex(6)}"
                    disk_bytes = f"{head}\n{body}\n{tail}\n".encode("utf-8")
                    name = f"{idx:06}.txt"
                    (directory / name).write_bytes(disk_bytes)
                    markers.append((head, tail))
                    parts.append(dict(
                        name=name, source=source, size=len(disk_bytes), sha256=_digest(disk_bytes),
                        raw_size=len(raw_bytes), raw_sha256=_digest(raw_bytes), wrapped=wrapped,
                    ))
            index = json.dumps(dict(sha256=_digest(data), size=len(data), parts=parts)).encode("utf-8")
            manifest = directory / "manifest.json"
            manifest.write_bytes(index)
            return cls(manifest, index, tuple(markers))
        except (OSError, ValueError) as exc:
            raise SplitError("无法保存完整审核材料") from exc

    def prompt(self, limit: int) -> str:
        prompt = (
            f"请通过本地只读文件工具读取 {json.dumps(str(self.manifest), ensure_ascii=False)}（禁止执行 shell 命令）。"
            "按 parts 顺序完整读取每个分片文件（与 manifest.json 同目录）：每个分片首行为 VB-START-* 随机标记、"
            "末行为 VB-END-* 随机标记，中间为审核 JSON 原文片段（为防超长单行截断，部分 \\n 转义后插入了换行，"
            "还原原文时忽略这些真实换行）。按序还原拼接为完整 UTF-8 JSON 并审核所有文件。无法完整读取时停止，不得给出结论。"
            '在返回的顶层 JSON 对象中新增 "read_receipt" 字符串数组，按 parts 顺序依次填入每个分片的首行标记与末行标记'
            "（即 [第0片首行, 第0片末行, 第1片首行, 第1片末行, ...]）。"
        )
        if len(prompt) > limit:
            raise SplitError("审核入口容量不足 (manual split)")
        return prompt

    def verify(self, raw_reply: str | None = None) -> None:
        if raw_reply is not None:
            parsed = _parse_receipt_object(raw_reply)
            receipt = parsed.get("read_receipt")
            if not isinstance(receipt, list) or receipt != self.expected_receipt:
                raise SplitError("审核者未按序提供完整的分片 read_receipt 标记")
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
            if len(index["parts"]) != len(self.tokens):
                raise invalid
            full = read(directory / "full.json", index["size"])
            if _digest(full) != index["sha256"]:
                raise invalid
            offset = 0
            for (head, tail), part in zip(self.tokens, index["parts"]):
                disk_bytes = read(directory / part["name"], part["size"])
                if _digest(disk_bytes) != part["sha256"]:
                    raise invalid
                text_part = disk_bytes.decode("utf-8")
                prefix, suffix = f"{head}\n", f"\n{tail}\n"
                if not (text_part.startswith(prefix) and text_part.endswith(suffix)):
                    raise invalid
                body = text_part[len(prefix):-len(suffix)]
                raw_bytes = (body.replace("\n", "") if part.get("wrapped") else body).encode("utf-8")
                if (len(raw_bytes) != part["raw_size"] or _digest(raw_bytes) != part["raw_sha256"]
                        or not full.startswith(raw_bytes, offset)):
                    raise invalid
                offset += len(raw_bytes)
            if offset != len(full):
                raise invalid
        except (OSError, RuntimeError, UnicodeDecodeError, KeyError, TypeError) as exc:
            raise invalid from exc
