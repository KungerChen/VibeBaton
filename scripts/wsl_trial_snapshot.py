"""定向验证的临时 Git 候选和跨进程在途合并。"""
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import uuid

from vibebaton.git_ops import _is_ephemeral_artifact, _is_link_or_reparse, _sanitized_git_env
from vibebaton.regression_lock import STUDIO_GATE, _try_lock, regression_state_dir

_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


@dataclass(frozen=True)
class Snapshot:
    sha: str
    tree: str
    env: dict[str, str]


_PRIVATE = re.compile(
    r"(^|/)(\.env(\.|$)|\.?(dsh|ssh|aws|gnupg|netrc|npmrc|pypirc|id_rsa|id_ed25519)(/|$)|"
    r"\.?(credentials?|secrets?|passwords?|tokens?)(/|$)|"
    r"[^/]*(credential|secret|password|token|private[-_]key)[^/]*\.(jsonl?|ya?ml|toml|ini|txt|cfg|env)|"
    r"[^/]*\.(pem|key|pfx|p12|env)$)"
)
_RUNTIME = {".git", ".bootstrap-runner", ".venv", "venv", "build", "dist", ".tox", ".cache", ".coverage",
            ".vscode", ".idea"}
_INPUT = {".py", ".pyi", ".pyw", ".js", ".mjs", ".ts", ".tsx", ".css", ".html", ".ps1", ".sh",
          ".json", ".toml", ".ini", ".cfg", ".yml", ".yaml", ".txt", ".md"}
_PROJECT_DIRS = ("tests/", "src/", "scripts/", "web/", "presets/", "prompts/", "fixtures/")


def _excluded(name):
    return (_PRIVATE.search(name) or _is_ephemeral_artifact(name) or _RUNTIME.intersection(name.split("/"))
            or re.match(r"^\.bootstrap-runner\.previous-[a-z0-9_]+(?:/|$)", name)
            or re.search(r"(?:^|/)[0-9a-f]{12}-(?:[0-9a-f]{12}|[0-9a-f]{32})-(?:linux|windows|native)\.jsonl$", name)
            or name == "tests/browser/out" or name.startswith("tests/browser/out/")
            or name in {"benchmarks/results/latest.json", "benchmarks/results/latest.md"}
            or name.endswith((".sqlite", ".sqlite3", ".db", ".log", ".egg-info")))


def _inputs(root, git, base):
    """从真实索引读取路径与模式，内容始终来自工作目录。"""
    indexed, new = {}, set()
    rows = git("ls-files", "-z", "-v", "--stage", "--cached", "--others", "--exclude-standard")
    for row in rows.split("\0")[:-1]:
        if row.startswith("? "):
            if not _excluded(row[2:].casefold()):
                new.add(row[2:])
            continue
        info, name = row.split("\t", 1)
        tag, mode, oid, stage = info.split()
        if tag != "H" or stage != "0" or mode not in ("100644", "100755"):
            raise RuntimeError(f"无法确认索引输入 {name}")
        if name in base or not _excluded(name.casefold()):
            indexed[name] = f"{mode} {oid}\t{name}\0"

    tracked = base | indexed.keys()
    if any(_PRIVATE.search(name.casefold()) for name in tracked):
        raise RuntimeError("候选包含敏感路径")
    files = set()

    def visit(folder, prefix):
        seen = set()
        with os.scandir(folder) as entries:
            for entry in entries:
                name = prefix + entry.name
                lower = name.casefold()
                known = name in tracked
                if not known and _excluded(lower) and not any(p.startswith(name + "/") for p in tracked):
                    continue
                if lower in seen:
                    raise RuntimeError(f"候选名称冲突 {name}")
                seen.add(lower)
                if _is_link_or_reparse(Path(entry.path)):
                    raise RuntimeError(f"无法安全复制链接 {name}")
                if entry.is_dir(follow_symlinks=False):
                    if name + "/" in new:
                        raise RuntimeError(f"无法确认嵌套仓库 {name}")
                    visit(entry.path, name + "/")
                    continue
                approved = (Path(lower).suffix in _INPUT or lower.startswith(_PROJECT_DIRS)
                            or name in (".gitignore", ".gitattributes"))
                if not known and name not in new:
                    if approved:
                        raise RuntimeError(f"依赖被忽略，无法确认输入 {name}")
                    continue
                if not known and not approved:
                    raise RuntimeError(f"无法确认新输入 {name}")
                if not stat.S_ISREG(entry.stat(follow_symlinks=False).st_mode):
                    raise RuntimeError(f"需要普通文件 {name}")
                files.add(name)

    visit(root, "")
    if not new <= files:
        raise RuntimeError("候选文件缺失")
    return indexed, files


@contextmanager
def snapshot(root: Path, sealed: bool = False) -> Iterator[Snapshot]:
    root = Path(root).resolve(strict=True)
    source = dict(_sanitized_git_env(), GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
                  GIT_NO_LAZY_FETCH="1")

    def git(*args, env=source, data=None):
        cmd = ["git", "-c", "core.fsmonitor=false", "-c", "core.splitIndex=false",
               "-c", f"core.hooksPath={os.devnull}", *args]
        return subprocess.check_output(cmd, cwd=root, env=env, input=data, **_NO_WINDOW).decode().rstrip("\n")

    def revision():
        top, objects, head, tree = git("rev-parse", "--path-format=absolute", "--show-toplevel",
                                       "--git-path", "objects", "HEAD", "HEAD^{tree}").splitlines()
        if Path(top).resolve() != root or os.pathsep in objects:
            raise RuntimeError("需要明确的仓库根目录和对象目录")
        return objects, head, tree

    origin = objects, head, tree = revision()
    base = set(git("ls-tree", "-rz", "--name-only", head).split("\0")[:-1])

    def capture(index):
        indexed, files = _inputs(root, git, base)
        paths = "".join(p + "\0" for p in files).encode()
        # 外部 clean 过滤器可执行本地命令，或把文件替换为指针。
        attrs = git("check-attr", "-z", "--stdin", "filter", data=paths).split("\0")
        if any(value not in ("unspecified", "unset") for value in attrs[2::3]):
            raise RuntimeError("无法确认 Git 过滤器处理的输入")
        if sealed:
            if files != base or git("status", "--porcelain", "-z", "--untracked-files=no"):
                raise RuntimeError("已封存候选存在本地变化")
            return Snapshot(head, tree, source.copy())
        env = dict(source, GIT_INDEX_FILE=str(index), GIT_OBJECT_DIRECTORY=str(index.parent),
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)
        # 仅沿用索引里的模式（尤其 Windows 的可执行位），绝不继承 stat 缓存。
        git("update-index", "-z", "--index-info", env=env,
            data="".join(indexed[p] for p in files if p in indexed).encode())
        git("update-index", "--add", "-z", "--stdin", env=env, data=paths)
        current = git("write-tree", env=env)
        if set(git("ls-tree", "-rz", "--name-only", current, env=env).split("\0")[:-1]) != files:
            raise RuntimeError("临时树丢失输入")
        if current == tree:
            return Snapshot(head, tree, env)
        # 固定元数据，同一基线和输入在不同进程中得到同一个提交号。无需用户身份或引用。
        who = "VibeBaton <snapshot@example.invalid> 1000000000 +0000"
        raw = f"tree {current}\nparent {head}\nauthor {who}\ncommitter {who}\n\ntargeted\n"
        sha = git("hash-object", "-w", "-t", "commit", "--stdin", env=env, data=raw.encode())
        return Snapshot(sha, current, env)

    with nullcontext() if sealed else tempfile.TemporaryDirectory(prefix="vb-target-") as directory:
        snap = capture(None if sealed else Path(directory) / "index")
        yield snap
        if capture(None if sealed else Path(directory) / "verify").tree != snap.tree or revision() != origin:
            raise RuntimeError("定向验证期间输入已变化")


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


@contextmanager
def _admission(path: Path):
    with path.open("a+b") as guard:
        while not _try_lock(guard):
            time.sleep(0.02)
        yield


def _receipt(key, nonce, code, proof):
    if type(code) is not int:
        raise RuntimeError("无效的定向验证退出码")
    valid = _digest([key, proof]) == nonce if code == 0 else proof is None
    if not valid:
        raise RuntimeError("在途验证结果不匹配")
    row = dict(request=key, run=nonce, exit_code=code, proof=proof)
    return json.dumps(dict(row, sha256=_digest(row))).encode()


def single_flight(root: Path, identity: dict, run: Callable[[], int]) -> int:
    """调用方提供快照、命令、版本、选项和平台策略。另绑定完整门禁上下文。"""
    key = _digest([identity, os.environ.get(STUDIO_GATE)])
    state = regression_state_dir(Path(root))
    folder = state / "targeted" / key
    guard, active, lock = folder / "join.lock", folder / "active", folder / "owner.lock"
    if any(_is_link_or_reparse(p) for p in (state, folder.parent, folder, guard, active, lock)):
        raise RuntimeError("不安全的在途验证目录")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # 短锁保护认领和发布，只有执行者长期持有 owner。退出或崩溃均由系统解锁。
    with lock.open("a+b") as owner:
        with _admission(guard):
            leader = _try_lock(owner)
            if leader:
                # 成功才公开随机原值。提前写入的文件或被改成零的失败码都不能报成功。
                proof = uuid.uuid4().hex
                nonce = _digest([key, proof])
                marker = folder / (nonce + ".tmp")
                with marker.open("x", encoding="ascii") as stream:
                    stream.write(nonce)
                marker.replace(active)
            else:
                nonce = active.read_text(encoding="ascii")
                if not re.fullmatch("[0-9a-f]{64}", nonce):
                    raise RuntimeError("在途验证标识无效")
            result = folder / (nonce + ".json")
            if os.path.lexists(result):
                raise RuntimeError("拒绝复用旧验证结果")
        if leader:
            code = run()
            with _admission(guard):
                if active.read_text(encoding="ascii") != nonce:
                    raise RuntimeError("在途验证标识已变化")
                raw = _receipt(key, nonce, code, proof if code == 0 else None)
                with result.open("xb") as stream:
                    stream.write(raw)
                owner.close()
            return code

        print(f"[vibebaton] 等待同一在途验证 {nonce}", flush=True)
        while True:
            time.sleep(0.05)
            with _admission(guard):
                # 下一轮可先于等待者获得锁，仍只读取加入时确认的那一轮。
                if active.read_text(encoding="ascii") != nonce or _try_lock(owner):
                    owner.close()
                    break
        if _is_link_or_reparse(result) or not result.is_file():
            raise RuntimeError("在途验证中断，缺少本轮结果")
        raw = result.read_bytes()
        row = json.loads(raw)
        code = row["exit_code"]
        if raw != _receipt(key, nonce, code, row["proof"]):
            raise RuntimeError("在途验证结果不匹配")
        print(f"[vibebaton] 共用验证结果 {result}，退出码 {code}", flush=True)
        return code
