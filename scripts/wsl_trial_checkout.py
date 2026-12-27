"""Pin a committed revision for an independent VibeBaton regression."""
from contextlib import chdir, contextmanager
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from wsl_trial import DISTRO, NO_WINDOW, git, wsl_executable


def repository(path):
    if any(os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")):
        raise RuntimeError("Unset Git checkout overrides before selecting a repository")
    return Path(git("rev-parse", "--show-toplevel", cwd=path).decode().strip()).resolve()


def revision(repo, name):
    if name is None and git("status", "--porcelain", "--untracked-files=normal", cwd=repo):
        raise RuntimeError("Uncommitted work is excluded. Commit first or explicitly select --ref HEAD")
    if name is not None and (not name or name.startswith("-")):
        raise ValueError("Expected a branch, tag or commit for --ref")
    value = git("rev-parse", "--verify", "--end-of-options", (name or "HEAD") + "^{commit}", cwd=repo)
    sha = value.decode().strip()
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Expected one full Git commit")
    return sha


def dependencies(repo, worktree):
    """Find a local installation built for the same web manifests, including linked worktrees."""
    common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=repo).decode().strip())
    for checkout in dict.fromkeys([repo, common.parent]):
        web = checkout / "web"
        modules = web / "node_modules"
        if not modules.is_dir():
            continue
        for name in ("package.json", "package-lock.json"):
            requested = worktree / "web" / name
            installed = web / name
            if requested.is_file() and (not installed.is_file() or
                    requested.read_text(encoding="utf-8") != installed.read_text(encoding="utf-8")):
                break
        else:
            return modules.resolve(strict=True)
    raise RuntimeError("No matching web/node_modules. Use --repo with a checkout containing this branch's dependencies")


@contextmanager
def checkout(repo, sha):
    # Keep the owned worktree separate from logs. Never force removal of a dirty checkout.
    parent = Path(tempfile.mkdtemp(prefix="vb-wsl-")).resolve()
    worktree = parent / "src"
    link = worktree / "web/node_modules"
    mounted = None
    try:
        git("worktree", "add", "--quiet", "--detach", str(worktree), sha, cwd=repo)
        try:
            if (worktree / "tests/test_web_fullstack.py").is_file():
                if link.parent.resolve() != link.parent or os.path.lexists(link):
                    raise RuntimeError("Unsafe or occupied web/node_modules path in temporary checkout")
                target = dependencies(repo, worktree)
                if os.name == "nt":
                    from _winapi import CreateJunction
                    CreateJunction(str(target), str(link))
                else:
                    link.symlink_to(target, target_is_directory=True)
                mounted = target
                if link.resolve() != mounted:
                    raise RuntimeError("Unexpected dependency link target")
            with chdir(worktree):
                yield worktree
        finally:
            if worktree.resolve() != worktree or worktree.parent != parent or not (worktree / ".git").is_file():
                raise RuntimeError(f"Temporary checkout changed, left in place: {worktree}")
            if mounted is not None:
                if link.parent.resolve() != link.parent or link.resolve() != mounted:
                    raise RuntimeError(f"Dependency link changed, left in place: {link}")
                if os.name == "nt" and link.is_junction():
                    link.rmdir()
                elif link.is_symlink():
                    link.unlink()
                else:
                    raise RuntimeError(f"Expected a dependency link: {link}")
            git("worktree", "remove", "--", str(worktree), cwd=repo)
    finally:
        if not os.path.lexists(worktree):
            parent.rmdir()


def check_platforms(linux, native):
    if not hasattr(sys, "monitoring"):
        raise RuntimeError("The Windows test observer needs Python 3.12 or later")
    if native and sys.platform != "win32":
        raise RuntimeError("Native Windows coverage requires a Windows host")
    if "test_web_fullstack.py" in native and not shutil.which("npm.cmd"):
        raise RuntimeError("The Windows web integration test needs npm.cmd")
    if linux:
        subprocess.run([
            wsl_executable(), "--distribution", DISTRO, "--cd", "/", "--exec",
            "/usr/bin/env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "LC_ALL=C.UTF-8",
            "/usr/bin/python3", "-I", "-B", "-c",
            "import sys, shutil, subprocess\n"
            "if not hasattr(sys, 'monitoring'): sys.exit('WSL needs Python 3.12 or later')\n"
            "if subprocess.check_output(['findmnt','-no','FSTYPE','/dev/shm']).strip() != b'tmpfs' "
            "or shutil.disk_usage('/dev/shm').free < 2 * 1024**3: sys.exit('WSL needs 2 GiB free on /dev/shm')\n"
            "print('WSL', sys.version.split()[0], subprocess.check_output(['git','--version']).decode().strip())",
        ], check=True, stdin=subprocess.DEVNULL, **NO_WINDOW)
