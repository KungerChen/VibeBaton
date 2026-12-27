"""Search project engineering lessons with Python 3.11+ and no external dependencies.

Run from a project root. Only --build writes files. Source format (one marker per
lesson, before the original Markdown, below a level-two or level-three heading):
<!-- lesson: WIN-001 | Short title | tags aliases | src/a.py, tests/a.py | WIN-002 -->
Only the ID and title are required. Use project-relative paths and stable IDs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile

DEFAULT_SOURCE = "docs/ENGINEERING_LESSONS.md"
ID = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]{3,}")
MARKER = re.compile(r"<!--\s*lesson:\s*(.*?)\s*-->")
WORD = re.compile(r"[a-z0-9_]+(?:[.-][a-z0-9_]+)*|[\u3400-\u9fff]+|[^\W\d_]+")
VERSION = 1


def parse(lines: list[str]) -> list[dict]:
    """Store one-based inclusive body ranges. Never copy lesson bodies into JSON."""
    entries = []
    ids = set()
    section = ""
    current = None
    fence = ""

    def finish(end: int) -> None:
        if current is not None:
            while end >= current["start"] and not lines[end - 1].strip():
                end -= 1
            if end < current["start"]:
                raise ValueError(f"{current['id']} 缺少正文")
            current["end"] = end
            entries.append(current)

    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if fence:
            if len(stripped) >= len(fence) and not stripped.strip(fence[0]):
                fence = ""
            continue
        code = re.match(r"^(~{3,}|```+)", stripped)
        if code:
            fence = code[1]
            continue
        heading = re.match(r"^#{2,3}\s+(.+)", line)
        marker = MARKER.fullmatch(stripped)
        if not marker and re.match(r"<!--\s*lesson\b", stripped, re.I):
            raise ValueError(f"第 {number} 行经验标记格式错误")
        if heading or marker or line == "---":
            finish(number - 1)
            current = None
            if heading:
                section = heading[1].strip()
            if not marker:
                continue
            fields = [field.strip() for field in marker[1].split("|")]
            if not 2 <= len(fields) <= 5 or not ID.fullmatch(fields[0]) or not fields[1]:
                raise ValueError(f"第 {number} 行需要 ID（如 WIN-001）、标题及可选的标签、文件、关联 ID")
            key, title, tags, paths, related = fields + [""] * (5 - len(fields))
            if key in ids:
                raise ValueError(f"第 {number} 行重复 ID {key}")
            ids.add(key)
            files = [p.strip().replace("\\", "/") for p in paths.split(",") if p.strip()]
            for p in files:
                if p.startswith(("/", "~")) or ":" in p or ".." in PurePosixPath(p).parts:
                    raise ValueError(f"{key} 需要仓库相对路径")
            current = dict(id=key, title=title, section=section, tags=tags.split(),
                           files=files, related=related.split(), start=number + 1)
        elif stripped and section and current is None:
            raise ValueError(f"第 {number} 行正文前缺少经验标记")
    if fence:
        raise ValueError("代码块未闭合")
    finish(len(lines))
    if not entries:
        raise ValueError("找不到经验标记，参见 --help")
    for entry in entries:
        refs = set(entry["related"])
        if refs - ids or entry["id"] in refs:
            raise ValueError(f"{entry['id']} 存在未知或指向自身的关联 ID")
    return entries


def checksum(source: str, entries: list[dict]) -> str:
    data = json.dumps(entries, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256((source + "\0" + data).encode()).hexdigest()


def generate(source: str, lines: list[str]) -> dict:
    entries = parse(lines)
    return {"version": VERSION, "sha256": checksum(source, entries), "entries": entries}


def load_index(path: Path, source: str, lines: list[str]) -> list[dict]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(saved, dict) and saved.get("version") == VERSION
                and saved.get("sha256") == checksum(source, saved.get("entries"))):
            return saved["entries"]
    except (OSError, ValueError, RecursionError):
        pass
    print("索引缺失、损坏或过期，按最新正文临时检索。请用 --build 更新。", file=sys.stderr)
    return parse(lines)


def write_index(path: Path, data: str) -> None:
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    name = Path(tmp.name)
    try:
        with tmp:
            tmp.write(data.encode("utf-8"))
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def rank(entries: list[dict], lines: list[str], query: str, files: list[str]) -> list[dict]:
    terms = set(WORD.findall(query.casefold()))
    targets = {p.replace("\\", "/").casefold().removeprefix("./") for p in files}
    targets.discard("")
    scored = []
    for entry in entries:
        paths = [p.casefold() for p in entry["files"]]
        title = " ".join([entry["id"], entry["title"], *entry["tags"]]).casefold()
        body = "\n".join(lines[entry["start"] - 1:entry["end"]]).casefold().replace("\\", "/")
        text = " ".join([title, entry["section"].casefold(), *paths, body])
        score = 0
        for target in targets:
            base = target.rsplit("/", 1)[-1]
            if target in paths or any(target.endswith("/" + p) for p in paths):
                score += 14
            elif target in body or ("/" not in target and any(p.endswith("/" + base) for p in paths)):
                score += 8
            elif base and base in body:
                score += 3
        for term in terms:
            if term.isdecimal() and not re.search(rf"(?<!\d){term}(?!\d)", text):
                continue
            if term in title:
                score += 9
            elif term in text:
                score += 5
            elif len(term) >= 3 and "\u3400" <= term[0] <= "\u9fff":
                # Adjacent Han pairs also match an unsegmented phrase, e.g. 门禁路径乱码.
                pairs = {term[i:i + 2] for i in range(len(term) - 1)}
                score += min(4, sum(pair in text for pair in pairs))
        if score:
            scored.append((score, entry))
    return [e for _, e in sorted(scored, key=lambda item: -item[0])]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="项目根目录（默认当前目录）")
    parser.add_argument("--source", default=DEFAULT_SOURCE, help="项目内的 Markdown 路径")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--build", action="store_true", help="生成同目录的 *_INDEX.json")
    mode.add_argument("--check", action="store_true", help="核对正文与索引，过期或缺失时返回非零")
    mode.add_argument("--id", nargs="+", help="按 ID 回读完整原文")
    parser.add_argument("--files", nargs="+", default=[], help="相关的项目文件路径")
    parser.add_argument("--query", default="", help="关键词、报错或符号，空格分隔")
    parser.add_argument("--limit", type=int, default=5, help="候选上限，默认 5")
    args = parser.parse_args(argv)
    lookup = bool(args.query.strip() or args.files)
    if sum([lookup, bool(args.id), args.build, args.check]) != 1 or args.limit < 1:
        parser.error("请选择 --build、--check、--id 或检索（--query 和/或 --files），--limit 必须为正数")
    root = args.root.resolve()
    doc = (root / args.source).resolve()
    if not doc.is_relative_to(root) or doc.suffix.lower() != ".md":
        parser.error("经验正文必须是项目内的 Markdown 文件")
    index = doc.with_name(doc.stem + "_INDEX.json")
    if index.is_symlink():
        parser.error("索引不能是符号链接")
    try:
        source = doc.read_text(encoding="utf-8-sig")
        lines = source.split("\n")
        if args.build or args.check:
            expected = generate(source, lines)
            data = json.dumps(expected, ensure_ascii=False, indent=2) + "\n"
            if args.build:
                write_index(index, data)
            elif not index.is_file() or index.read_text(encoding="utf-8") != data:
                raise ValueError("索引缺失或不一致，请运行 --build")
            action = "已生成" if args.build else "已核对"
            print(f"{action} {index.name}，共 {len(expected['entries'])} 条")
            return 0
        entries = load_index(index, source, lines)
        if args.id:
            by_id = {e["id"]: e for e in entries}
            keys = list(dict.fromkeys(k.upper() for k in args.id))
            if any(k not in by_id for k in keys):
                raise ValueError("找不到指定的经验 ID")
            results = [by_id[k] for k in keys]
        else:
            results = rank(entries, lines, args.query, args.files)
            if not results:
                print("未命中。请换用文件名、错误码或更短的关键词。")
            elif len(results) > args.limit:
                print(f"显示前 {args.limit} / {len(results)} 条，可用 --limit 扩大范围")
            results = results[:args.limit]
        for entry in results:
            refs = "  关联 " + " ".join(entry["related"]) if entry["related"] else ""
            print(f"{entry['id']}  {entry['title']}  L{entry['start']}-{entry['end']}{refs}")
            if args.id:
                print("\n".join(lines[entry["start"] - 1:entry["end"]]))
        return 0
    except (ValueError, OSError) as exc:
        detail = exc.strerror if isinstance(exc, OSError) else str(exc)
        print(f"经验库错误：{detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
