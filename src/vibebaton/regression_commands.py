"""Identify full suites and exact modules without running commands or importing tests."""

from __future__ import annotations

import re
import shlex
from fnmatch import fnmatch
from itertools import groupby
from pathlib import Path

_Inspection = tuple[str, Path | None, list[str] | None]
DISCOVERY_FLAGS = ("--keep-going", "--no-retry")
_PYTEST_SOURCE = re.compile(rb"(?m)^(?:async )?def test_|^class Test\w*\s*:|^\s*(?:from|import) pytest\b")


def _selection(paths: list[str], tests: Path) -> str:
    """An explicit module remains targeted, even in a one-module checkout."""
    if not paths:
        return "full"
    if len(set(paths)) == 1:
        return "targeted"
    inventory = set(tests.glob("test_*.py"))
    names = {tests / (Path(p.replace("\\", "/")).stem + ".py") for p in paths}
    if inventory and inventory <= names:
        return "full" if inventory == names else "reject"
    return "targeted"


def classify_discovery(tool: str, args: list[str], workdir: Path, *, repo: Path | None = None) -> str:
    """Inspect pytest or unittest arguments (including the optional 'discover' verb)."""
    pytest = tool == "pytest"
    repo = (repo or (workdir.parent if workdir.name.lower() == "tests" else workdir)).resolve()
    tests = repo / "tests"
    discover = not pytest and "discover" in args
    paths, options = [], {}
    unsafe = False
    tokens = iter(args)
    for arg in tokens:
        key, _, value = arg.partition("=")
        if key in ("-h", "--help", "-V", "--version") or arg.startswith("-k"):
            return "targeted"
        if pytest and (arg.startswith("-m") or key in ("--co", "--collect-only", "--collectonly", "--fixtures",
                      "--lf", "--last-failed", "--deselect", "--ignore", "--ignore-glob", "--markers",
                      "--fixtures-per-test")):
            return "targeted"
        if (re.fullmatch("-[vqs]+" if pytest else "-[vq]+", arg) or arg in ("--verbose", "--quiet", "--")
                or discover and arg == "discover"):
            continue
        if discover and (key in ("--start-directory", "--pattern", "--top-level-directory")
                         or arg.startswith(("-s", "-p", "-t"))):
            opt = key[2] if key.startswith("--") else key[1]
            options[opt] = value or (arg[2:] if not key.startswith("--") else "") or next(tokens, "")
        elif arg.startswith("-"):
            unsafe = True
            if arg == "--durations" or pytest and arg in ("-c", "--config-file", "-p", "--maxfail", "-n", "-o", "-W"):
                next(tokens, None)
        else:
            paths.append(arg.replace("\\", "/"))
    if discover:
        options.update(zip("spt", paths))
        if (workdir / options.get("s", ".").replace("\\", "/")).resolve() not in (repo, tests):
            return "targeted"
        pattern = options.get("p", "test*.py")
        if not any(c in pattern for c in "*?["):
            return "targeted"
        if pattern not in ("test*.py", "test_*.py", "*.py", "*"):
            modules = list(tests.glob("test_*.py"))
            if not modules or not all(fnmatch(m.name, pattern) for m in modules):
                return "targeted"
        paths = []
    elif any((not pytest and p == "tests") or (workdir / p).resolve() in (repo, tests)
             or Path(p).name in ("test_*.py", "test*.py", "*.py") and (workdir / p).parent.resolve() == tests for p in paths):
        unsafe |= len(paths) > 1
        paths = []
    elif not pytest:
        paths = [p.removeprefix("tests.") for p in paths]
    if any("::" in p or not pytest and "." in Path(p).name.removesuffix(".py") for p in paths):
        return "targeted"
    result = _selection(paths, tests)
    return "reject" if unsafe and (result == "full" or not any(p.endswith(".py") or "test_" in p for p in paths)) else result


def _parallel(args: list[str], script: Path, workdir: Path, named: list[str]) -> _Inspection:
    entry = (workdir / script).resolve()
    root = entry.parent.parent
    flags, modules = [], []
    tokens = iter(args)
    for arg in tokens:
        if not arg.startswith("-"):
            modules.append(arg)
            continue
        flags.append(arg)
        if arg in ("--keep-going", "--no-retry") or re.fullmatch(r"-j=?\d+", arg):
            continue
        option, sep, value = arg.partition("=")
        if option not in ("-j", "--heavy-jobs", "--metrics-dir", "--root"):
            return ("other" if arg in ("-h", "--help") else "reject"), None, None
        if not sep:
            value = next(tokens, "")
            flags.append(value)
        if not value or value.startswith("-") or option in ("-j", "--heavy-jobs") and not value.isdecimal():
            return "reject", None, None
        if option == "--root":
            root = (workdir / value.replace("\\", "/")).resolve()
    paths = [m.replace("\\", "/") for m in modules]
    intent = _selection([Path(m).stem + ".py" for m in paths], root / "tests")
    if intent == "full" and root != workdir.resolve():
        return "other", root, flags
    if intent == "targeted" and entry == workdir.resolve() / "scripts/run_tests_parallel.py":
        if root != workdir.resolve() or not all(re.fullmatch(r"(?:\./)?(?:tests/)?test_\w+(?:\.py)?", p) for p in paths):
            return "reject", None, None
        named.extend(dict.fromkeys(Path(p).stem + ".py" for p in paths))
    return intent, None if modules else root, flags


def discovery_modules(tool: str, args: list[str], workdir: Path) -> list[str]:
    """Only plain module lists. Preserve discovery filters, repeats and plugin options in the CLI."""
    tests = workdir if workdir.name == "tests" else workdir / "tests"
    names = []
    for arg in args:
        if arg in ("--verbose", "--quiet") or re.fullmatch("-[vq]+", arg):
            continue
        path = arg.replace("\\", "/")
        if tool == "unittest" and re.fullmatch(r"tests\.test_\w+", path):
            path = path.replace(".", "/") + ".py"
        if workdir.name == "tests":
            if tool == "unittest" and re.fullmatch(r"test_\w+", path):
                path += ".py"
            path = "tests/" + path.removeprefix("./")
        if not re.fullmatch(r"(?:\./)?tests/test_\w+\.py", path):
            return []
        name = Path(path).name
        module = tests / name
        if name in names or not module.is_file() or module.resolve() != module.absolute():
            return []
        if tool == "pytest" and _PYTEST_SOURCE.search(module.read_bytes()):
            return []  # Native pytest functions, fixtures and marks need pytest collection.
        names.append(name)
    return names


def _invocation(words: list[str], workdir: Path, named: list[str]) -> _Inspection:
    """Return intent, legacy direct lock root, native parallel options."""
    tokens = iter(words)
    script = Path(next(tokens).replace("\\", "/"))
    python = re.fullmatch(r"(?:py|python[\d.]*)(?:\.exe)?", script.name, re.I)
    via_module = False
    if python:
        for word in tokens:
            if word in ("-X", "-W"):
                next(tokens, None)
            elif not re.fullmatch(r"-(?:[BuEsSIqOv]+|[XW].+|3(?:\.\d+)?)", word):
                if word == "-m":
                    via_module = True
                    word = next(tokens, "")
                    if word.startswith("scripts."):
                        word = word.replace(".", "/") + ".py"
                script = Path(word.replace("\\", "/"))
                break
    name = script.name.lower().removesuffix(".exe")
    args = list(tokens)
    if name in ("pytest", "py.test", "unittest"):
        tool = name.replace("py.test", "pytest")
        intent = classify_discovery(tool, args, workdir)
        if intent == "targeted" and script.parent == Path(".") and (not python or via_module):
            named.extend(discovery_modules(tool, args, workdir))
        return intent, None, list(DISCOVERY_FLAGS) if named else None
    if script.parent.name.lower() == "scripts":
        if name == "run_tests_parallel.py":
            return _parallel(args, script, workdir, named)
        if name == "run_wsl_regression.py":
            if args == ["--milestone"]:
                return "full", workdir.resolve(), None
            if args[:1] == ["--standalone"]:
                return "standalone", None, None
    return "other", None, None


def _inspect(command: str, workdir: Path, named: list[str]) -> _Inspection:
    if not re.search(r"py\.?test|unittest|run_tests_parallel|run_wsl_regression", command, re.I):
        return "other", None, None
    separators = "&|;<>\r\n"
    lexer = shlex.shlex(command, posix=True, punctuation_chars=separators)
    lexer.whitespace_split = True
    lexer.whitespace = " \t"
    lexer.commenters = lexer.escape = ""  # Keep Windows paths intact.
    try:
        words = list(lexer)
    except ValueError:
        return "other", None, None
    parts = [list(group) for sep, group in groupby(words, lambda w: bool(w) and not w.strip(separators)) if not sep]
    for part in parts:
        if Path(part[0]).stem.lower() in ("cmd", "bash", "sh", "powershell", "pwsh", "uv", "poetry", "pipenv", "env"):
            while len(part) > 1 and (part[1].startswith("-") or part[1].lower() in ("run", "/c", "/s", "/d")
                                     or re.match(r"\w+=", part[1])):
                part.pop(1)
            if len(part) > 1 and classify_regression(" ".join(part[1:]), workdir) in ("full", "standalone", "reject"):
                return "reject", None, None
        result = _invocation(part, workdir, named if len(part) == len(words) else [])
        if len(part) == len(words):
            return result
        if result[0] in ("full", "standalone", "reject"):
            return "reject", None, None
    return "other", None, None


def inspect_regression(command: str, workdir: Path) -> _Inspection:
    return _inspect(command, workdir, [])


def targeted_modules(command: str, workdir: Path) -> list[str]:
    names: list[str] = []
    _inspect(command, workdir, names)
    return names


def classify_regression(command: str, workdir: Path) -> str:
    return inspect_regression(command, workdir)[0]


def parallel_options(command: str) -> list[str] | None:
    return inspect_regression(command, Path.cwd())[2]
