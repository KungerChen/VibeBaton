"""Bind Studio's Vite build to the contents of both the checkout and the bundle."""

import hashlib
import json
import tempfile
from collections.abc import Iterable
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ._atomic_fs import atomic_replace, suppress_unlink

_STAMP = ".studio-build"


def _digest(base: Path, paths: Iterable[Path]) -> str:
    result = hashlib.sha256()
    for path in sorted(paths):
        result.update(path.relative_to(base).as_posix().encode() + b"\0")
        result.update(hashlib.sha256(path.read_bytes()).digest())
    return result.hexdigest()


def web_inputs(root: Path) -> str:
    web = root / "web"
    files = [p for p in web.iterdir() if p.is_file() and (
        p.name.startswith(("vite.config.", "tsconfig", ".env"))
        or p.name in ("index.html", "package.json", "package-lock.json"))]
    files.extend(p for folder in ("src", "public") for p in (web / folder).rglob("*") if p.is_file())
    return _digest(web, files)


def web_packages_match(web: Path) -> bool:
    """Whether node_modules holds what package-lock.json asks for. npm notes there what it has installed."""
    try:
        wanted, installed = (json.loads(path.read_text(encoding="utf-8"))["packages"] for path in (
            web / "package-lock.json", web / "node_modules/.package-lock.json"))
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False
    if not isinstance(wanted, dict) or not isinstance(installed, dict):
        return False
    # Packages for other systems are optional, and npm leaves them out.
    for name, package in wanted.items():
        if not name:
            continue
        if not isinstance(package, dict):
            return False
        if package.get("optional"):
            continue
        entry = installed.get(name)
        if not isinstance(entry, dict) or entry.get("version") != package.get("version"):
            return False
    return True


class _Entries(HTMLParser):
    def __init__(self, dist: Path) -> None:
        super().__init__()
        self.dist = dist.resolve()
        self.script = False

    def handle_starttag(self, tag, attrs):
        attr = {"script": "src", "link": "href"}.get(tag)
        url = urlsplit(dict(attrs).get(attr) or "")
        if not url.scheme and not url.netloc and url.path:
            asset = (self.dist / unquote(url.path).lstrip("/")).resolve()
            if not asset.is_relative_to(self.dist) or not asset.is_file() or not asset.stat().st_size:
                raise ValueError(f"Invalid Studio asset: {url.path}")
            self.script |= tag == "script"


def web_digest(root: Path) -> str:
    dist = root / "web/dist"
    entries = _Entries(dist)
    entries.feed((dist / "index.html").read_text(encoding="utf-8"))
    entries.close()
    if not entries.script:
        raise ValueError("Studio index has no local script")
    return _digest(dist, (p for p in dist.rglob("*") if p != dist / _STAMP and p.is_file()))


def needs_web_build(root: Path) -> bool:
    web = root / "web"
    stamp = web / "dist" / _STAMP
    try:
        if not (web / "package.json").exists() and not stamp.exists():
            # A standalone prebuilt distribution has no npm project to rebuild.
            when = (web / "dist/index.html").stat().st_mtime_ns
            files = (web / "index.html", *(web / "src").rglob("*"))
            return any(p.stat().st_mtime_ns > when for p in files if p.is_file())
        return stamp.read_text(encoding="ascii") != web_inputs(root) + ":" + web_digest(root)
    except (OSError, ValueError):
        return True


def record_web_build(root: Path, inputs: str) -> None:
    bundle = web_digest(root)
    if inputs != web_inputs(root):
        raise ValueError("Studio sources changed during the build. Please relaunch Studio.")
    dist = root / "web" / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=dist, delete=False)
    try:
        with tmp:
            tmp.write(f"{inputs}:{bundle}".encode("ascii"))
        atomic_replace(tmp.name, dist / _STAMP)
    finally:
        suppress_unlink(tmp.name)
