"""Check a phase's code volume against its budget with the standard library only.

Counts lines of production code (src/vibebaton, and web/src except tests) and of
test code (tests, plus web/src *.test.ts(x) and testSupport) at a base commit
and in the working tree, then exits with status 1 when a budget is exceeded.
Budgets are command-line arguments, so only the RFC that runs this gate can
change them. Run it at a phase's acceptance (its last milestone or final gate),
not after every task: a phase may add code before it removes code.
"""
from __future__ import annotations

import argparse
import gzip
import os
from pathlib import Path
import subprocess
import sys

_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}

DEFAULT_GROWTH_CAPS = {"src/vibebaton/web_server.py": 200, "src/vibebaton/engine.py": 200}


def area(path: str) -> str | None:
    """Return "production", "test" or None for a repository-relative POSIX path."""
    if path.startswith("tests/"):
        return "test"
    if path.startswith("src/vibebaton/"):
        return "production"
    if path.startswith("web/src/"):
        if path.endswith((".test.ts", ".test.tsx")) or "/testSupport/" in path or "/__tests__/" in path:
            return "test"
        return "production"
    return None


def count_lines(data: bytes) -> int | None:
    """Count lines, including an unterminated last line; None for binary content."""
    if b"\0" in data:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True,
                          check=True, **_NO_WINDOW).stdout


def base_lines(repo: Path, rev: str) -> dict[str, int]:
    blobs: list[tuple[str, bytes]] = []
    for entry in git(repo, "ls-tree", "-r", "-z", rev).split(b"\0"):
        if not entry:
            continue
        meta, raw_path = entry.split(b"\t", 1)
        mode, kind, sha = meta.split()
        path = raw_path.decode("utf-8")
        if kind == b"blob" and mode != b"120000" and area(path):
            blobs.append((path, sha))
    batch = git(repo, "cat-file", "--batch", stdin=b"".join(sha + b"\n" for _, sha in blobs))
    counts: dict[str, int] = {}
    position = 0
    for path, _ in blobs:
        header_end = batch.index(b"\n", position)
        size = int(batch[position:header_end].split()[2])
        lines = count_lines(batch[header_end + 1:header_end + 1 + size])
        position = header_end + 2 + size
        if lines is not None:
            counts[path] = lines
    return counts


def worktree_lines(repo: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for raw_path in git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0"):
        path = raw_path.decode("utf-8")
        file = repo / path
        if area(path) and file.is_file() and not file.is_symlink():
            lines = count_lines(file.read_bytes())
            if lines is not None:
                counts[path] = lines
    return counts


def bundle_gzip(repo: Path) -> int | None:
    chunks = (repo / "web" / "dist" / "assets").glob("index-*.js")
    return max((len(gzip.compress(chunk.read_bytes(), compresslevel=9)) for chunk in chunks), default=None)


def growth_cap(text: str) -> tuple[str, int]:
    path, separator, value = text.rpartition("=")
    if not separator or not path:
        raise argparse.ArgumentTypeError(f"需要 路径=行数，收到 {text!r}")
    return path.replace("\\", "/"), int(value)


def total(counts: dict[str, int], kind: str | None = None) -> int:
    return sum(lines for path, lines in counts.items() if kind is None or area(path) == kind)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="仓库或工作树根目录，默认当前目录")
    parser.add_argument("--base", help="基准提交，默认取 HEAD 与 main 的分叉点")
    parser.add_argument("--max-net-total", type=int, default=0, help="生产加测试净增上限，默认 0")
    parser.add_argument("--max-net-production", type=int, help="生产代码净增上限，界面期用 0")
    parser.add_argument("--max-file-lines", type=int, default=1500, help="生产文件行数上限，基准时已超出的文件不受此限，默认 1500")
    parser.add_argument("--file-growth", type=growth_cap, action="append", default=[], metavar="PATH=N",
                        help="单个文件的净增上限，可重复；默认 web_server.py 与 engine.py 各 200")
    parser.add_argument("--max-bundle-gzip", type=int, metavar="BYTES", help="web/dist 首屏主包 gzip 后的字节上限")
    args = parser.parse_args(argv)

    try:
        if args.base:
            base = git(args.repo, "rev-parse", "--verify", f"{args.base}^{{commit}}")
        else:
            base = git(args.repo, "merge-base", "HEAD", "main")
        base_rev = base.decode().strip()
        before, after = base_lines(args.repo, base_rev), worktree_lines(args.repo)
    except subprocess.CalledProcessError as exc:
        print(f"体量检查出错：{exc.stderr.decode('utf-8', 'replace').strip()}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"体量检查出错：{exc}", file=sys.stderr)
        return 2

    print(f"体量检查：基准 {base_rev[:8]} → 当前工作区")
    for label, kind in (("生产代码", "production"), ("测试代码", "test"), ("合计", None)):
        old, new = total(before, kind), total(after, kind)
        print(f"  {label} {old:,} → {new:,}（{new - old:+,}）")

    failures: list[str] = []
    net_total = total(after) - total(before)
    if net_total > args.max_net_total:
        failures.append(f"生产加测试净增 {net_total:+,} 行，超过预算 {args.max_net_total:,} 行")
    net_production = total(after, "production") - total(before, "production")
    if args.max_net_production is not None and net_production > args.max_net_production:
        failures.append(f"生产代码净增 {net_production:+,} 行，超过预算 {args.max_net_production:,} 行")
    for path, lines in sorted(after.items()):
        if area(path) == "production" and lines > args.max_file_lines and before.get(path, 0) <= args.max_file_lines:
            failures.append(f"{path} 有 {lines:,} 行，超过单文件上限 {args.max_file_lines:,} 行")
    for path, cap in {**DEFAULT_GROWTH_CAPS, **dict(args.file_growth)}.items():
        growth = after.get(path, 0) - before.get(path, 0)
        if growth > cap:
            failures.append(f"{path} 净增 {growth:+,} 行，超过上限 {cap:,} 行")
    if args.max_bundle_gzip is not None:
        size = bundle_gzip(args.repo)
        if size is None:
            failures.append("找不到 web/dist/assets/index-*.js：先构建前端再检查首屏主包")
        else:
            print(f"  首屏主包 gzip {size:,} 字节")
            if size > args.max_bundle_gzip:
                failures.append(f"首屏主包 gzip {size:,} 字节，超过预算 {args.max_bundle_gzip:,} 字节")

    if failures:
        print("未通过：")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("通过")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
