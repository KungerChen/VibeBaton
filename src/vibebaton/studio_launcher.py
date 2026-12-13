"""Silent desktop launcher, startup splash screen, and restart helper for VibeBaton Studio."""

from __future__ import annotations

import argparse
from contextlib import suppress
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.error import URLError
from urllib.request import urlopen

from . import studio_settings, web_auth
from .cli_runner import _which_without_curdir
from .credentials import default_credentials_path
from .desktop_app import launch_studio_window

_SPLASH_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>VibeBaton Studio</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f6f7f9;
      --card: #ffffff;
      --text: #111827;
      --muted: #6b7280;
      --border: #e5e7eb;
      --accent: #2563eb;
      --track: #e5e7eb;
      --danger: #dc2626;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0f1115;
        --card: #161920;
        --text: #f3f4f6;
        --muted: #9ca3af;
        --border: #262b36;
        --accent: #60a5fa;
        --track: #262b36;
        --danger: #f87171;
      }
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      height: 100%;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }
    body {
      display: grid;
      place-items: center;
      padding: 24px;
    }
    .splash {
      width: min(380px, 100%);
      padding: 32px 28px;
      border: 1px solid var(--border);
      border-radius: 16px;
      background: var(--card);
      text-align: center;
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.08);
    }
    .splash__logo {
      width: 52px;
      height: 52px;
      margin: 0 auto 16px;
      display: grid;
      place-items: center;
      border-radius: 14px;
      background: color-mix(in srgb, var(--accent) 12%, transparent);
      color: var(--accent);
    }
    .splash__title {
      margin: 0;
      font-size: 18px;
      font-weight: 600;
      letter-spacing: -0.01em;
    }
    .splash__status {
      margin: 10px 0 18px;
      min-height: 20px;
      font-size: 13px;
      color: var(--muted);
    }
    .splash__status[data-error="true"] {
      color: var(--danger);
      word-break: break-word;
    }
    .splash__track {
      height: 4px;
      width: 100%;
      overflow: hidden;
      border-radius: 999px;
      background: var(--track);
    }
    .splash__bar {
      height: 100%;
      width: 42%;
      border-radius: 999px;
      background: var(--accent);
      animation: baton-slide 1.15s ease-in-out infinite;
    }
    .splash__track[hidden] {
      display: none;
    }
    .splash__log {
      margin: 12px 0 0;
      font-size: 12px;
      color: var(--muted);
      word-break: break-all;
    }
    @keyframes baton-slide {
      0% { transform: translateX(-110%); }
      100% { transform: translateX(260%); }
    }
  </style>
</head>
<body>
  <main class="splash" role="status" aria-live="polite">
    <div class="splash__logo" aria-hidden="true">
      <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M5 17 17 5" />
        <circle cx="18" cy="4" r="2" />
        <circle cx="5" cy="18" r="2" />
      </svg>
    </div>
    <h1 class="splash__title">VibeBaton Studio</h1>
    <p id="status" class="splash__status">Starting...</p>
    <div id="track" class="splash__track"><div class="splash__bar"></div></div>
    <p id="log" class="splash__log" hidden></p>
  </main>
  <script>
    const zh = /^zh\\b/i.test(navigator.language || '');
    const LABELS = {
      starting: zh ? '正在启动 Studio…' : 'Starting Studio…',
      stopping_old: zh ? '正在清理旧服务进程…' : 'Stopping previous instance…',
      building_web: zh ? '正在构建前端资源…' : 'Building Studio assets…',
      starting_server: zh ? '正在启动本地服务…' : 'Starting local server…',
      ready: zh ? '已就绪，正在进入…' : 'Ready, opening Studio…',
    };
    const statusEl = document.getElementById('status');
    const trackEl = document.getElementById('track');
    const logEl = document.getElementById('log');
    statusEl.textContent = LABELS.starting;

    async function poll() {
      try {
        const res = await fetch('/status', { cache: 'no-store' });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        if (data.phase === 'ready' && data.url) {
          statusEl.textContent = LABELS.ready;
          window.location.replace(data.url);
          return;
        }
        if (data.phase === 'error') {
          statusEl.dataset.error = 'true';
          statusEl.textContent = data.message || (zh ? '启动失败' : 'Failed to start Studio');
          trackEl.hidden = true;
          if (data.log_path) {
            logEl.hidden = false;
            logEl.textContent = (zh ? '日志文件：' : 'Log: ') + data.log_path;
          }
          return;
        }
        statusEl.textContent = LABELS[data.phase] || LABELS.starting;
      } catch {
        // Keep polling briefly while the launcher initializes.
      }
      setTimeout(poll, 220);
    }
    poll();
  </script>
</body>
</html>
"""


def default_install_root() -> Path:
    return Path(__file__).resolve().parents[2]


def studio_log_path(credentials_path: Path | None = None) -> Path:
    return default_credentials_path(credentials_path).parent / "studio.log"


def resolve_python_executable(install_root: Path, *, windowed: bool) -> Path:
    """Resolve the repo venv Python interpreter, preferring pythonw.exe for silent Windows launches."""
    if sys.platform == "win32":
        names = ("pythonw.exe", "python.exe") if windowed else ("python.exe",)
        for name in names:
            candidate = install_root / ".venv" / "Scripts" / name
            if candidate.is_file():
                return candidate
        current = Path(sys.executable)
        if windowed and current.name.lower() == "python.exe":
            sibling = current.with_name("pythonw.exe")
            if sibling.is_file():
                return sibling
        return current
    venv_bin = install_root / ".venv" / "bin" / "python"
    return venv_bin if venv_bin.is_file() else Path(sys.executable)


def needs_web_build(install_root: Path) -> bool:
    """Return True when ``web/dist/index.html`` is missing or older than ``web/src`` inputs."""
    web_dir = install_root / "web"
    dist_index = web_dir / "dist" / "index.html"
    if not dist_index.is_file():
        return True
    dist_mtime = dist_index.stat().st_mtime
    for rel in ("index.html", "package.json"):
        candidate = web_dir / rel
        if candidate.is_file() and candidate.stat().st_mtime > dist_mtime:
            return True
    src_dir = web_dir / "src"
    if src_dir.is_dir():
        for root, _, files in os.walk(src_dir):
            for name in files:
                path = Path(root) / name
                try:
                    if path.stat().st_mtime > dist_mtime:
                        return True
                except OSError:
                    continue
    return False


def _is_port_listening(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except OSError:
        return False


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_uint32()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) == 0:
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wait_pid_exit(pid: int, timeout_sec: float = 5.0) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            return
        time.sleep(0.1)


def _stop_existing_studio_on_port(port: int, timeout_sec: float = 4.0) -> None:
    """Terminate an older VibeBaton Studio listener holding ``port`` on Windows."""
    if not _is_port_listening(port):
        return
    if sys.platform != "win32":
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline and _is_port_listening(port):
            time.sleep(0.15)
        return
    ps_script = (
        f"$conns = Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue; "
        "foreach ($c in $conns) { "
        "$p = Get-CimInstance Win32_Process -Filter \"ProcessId = $($c.OwningProcess)\" -ErrorAction SilentlyContinue; "
        "if ($p -and $p.CommandLine -match 'vibebaton(\\.exe|\\s+-m\\s+vibebaton|\\s+ui)') { "
        "Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue } }"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            timeout=5,
        )
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline and _is_port_listening(port):
        time.sleep(0.15)


def _build_env(install_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    src_path = str((install_root / "src").resolve())
    existing = env.get("PYTHONPATH", "")
    parts = [p for p in existing.split(os.pathsep) if p] if existing else []
    if src_path not in parts:
        env["PYTHONPATH"] = os.pathsep.join([src_path, *parts])
    env["PYTHONUTF8"] = "1"
    return env


def _run_web_build(install_root: Path, *, show_console: bool, log_file: Path) -> None:
    web_dir = install_root / "web"
    npm = _which_without_curdir("npm.cmd" if sys.platform == "win32" else "npm", os.environ) or shutil.which(
        "npm.cmd" if sys.platform == "win32" else "npm"
    )
    if not npm:
        return
    creationflags = 0 if show_console else getattr(subprocess, "CREATE_NO_WINDOW", 0)
    node_modules = web_dir / "node_modules"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8") as handle:
        if not node_modules.exists():
            subprocess.run(
                [npm, "--prefix", str(web_dir), "ci"],
                check=True,
                stdout=subprocess.PIPE if not show_console else None,
                stderr=subprocess.STDOUT if not show_console else None,
                creationflags=creationflags,
            )
        cmd = [npm, "--prefix", str(web_dir), "run", "build"]
        try:
            is_linked_modules = node_modules.is_symlink() or node_modules.resolve() != node_modules
        except OSError:
            is_linked_modules = False
        if is_linked_modules:
            cmd.extend(["--", "--configLoader", "runner"])
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        if res.stdout:
            handle.write(res.stdout)
        if res.returncode != 0:
            raise RuntimeError(f"Frontend build failed (exit {res.returncode}). See {log_file}")


def _wait_for_health(port: int, timeout_sec: float = 30.0) -> None:
    url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except (OSError, URLError):
            pass
        time.sleep(0.15)
    raise TimeoutError(f"VibeBaton Studio did not become ready on port {port} within {timeout_sec:.0f}s")


def _target_studio_url(port: int, credentials_path: Path | None = None) -> str:
    cred_path = default_credentials_path(credentials_path).resolve()
    remote_auth = web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(cred_path))
    if not remote_auth.is_enabled():
        return f"http://127.0.0.1:{port}/"
    code = web_auth.issue_desktop_code(cred_path)
    return f"http://127.0.0.1:{port}/?desktop={code}"


def _spawn_studio_server(
    *,
    install_root: Path,
    repo_path: Path,
    port: int,
    show_console: bool,
    exit_on_disconnect: bool,
    log_file: Path,
) -> subprocess.Popen[Any]:
    python_exe = resolve_python_executable(install_root, windowed=not show_console)
    cmd = [
        str(python_exe),
        "-m",
        "vibebaton",
        "ui",
        "--repo",
        str(repo_path),
        "--port",
        str(port),
        "--no-open",
    ]
    if exit_on_disconnect:
        cmd.append("--exit-on-disconnect")
    env = _build_env(install_root)
    if show_console and sys.platform == "win32":
        return subprocess.Popen(
            cmd,
            cwd=str(install_root),
            env=env,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_file.open("a", encoding="utf-8")
    kwargs: dict[str, Any] = {
        "cwd": str(install_root),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": log_handle,
        "stderr": subprocess.STDOUT,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(cmd, **kwargs)
    finally:
        with suppress(OSError):
            log_handle.close()


def spawn_restart_launcher(
    *,
    repo_path: Path,
    port: int,
    wait_pid: int,
    credentials_path: Path | None = None,
    exit_on_disconnect: bool = True,
    install_root: Path | None = None,
) -> None:
    """Spawn a detached launcher helper that waits for the current server to stop, rebuilds if needed, and starts anew."""
    root = install_root or default_install_root()
    cred = default_credentials_path(credentials_path)
    show_console = studio_settings.load_show_console_on_launch(cred)
    python_exe = resolve_python_executable(root, windowed=not show_console)
    cmd = [
        str(python_exe),
        "-m",
        "vibebaton.studio_launcher",
        "--restart",
        "--wait-pid",
        str(wait_pid),
        "--repo",
        str(repo_path),
        "--port",
        str(port),
        "--no-open",
    ]
    if not exit_on_disconnect:
        cmd.append("--no-exit-on-disconnect")
    if show_console:
        cmd.append("--console")
    log_file = studio_log_path(cred)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handle = log_file.open("a", encoding="utf-8")
    kwargs: dict[str, Any] = {
        "cwd": str(root),
        "env": _build_env(root),
        "stdin": subprocess.DEVNULL,
        "stdout": handle,
        "stderr": subprocess.STDOUT,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)
    finally:
        with suppress(OSError):
            handle.close()


class _SplashState:
    def __init__(self, log_path: Path) -> None:
        self._lock = threading.Lock()
        self.phase = "starting"
        self.message = ""
        self.url = ""
        self.log_path = str(log_path)

    def set(self, phase: str, *, message: str = "", url: str = "") -> None:
        with self._lock:
            self.phase = phase
            self.message = message
            self.url = url

    def snapshot(self) -> dict[str, str]:
        with self._lock:
            return {
                "phase": self.phase,
                "message": self.message,
                "url": self.url,
                "log_path": self.log_path,
            }


class _SplashHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, state: _SplashState) -> None:
        self.splash_state = state

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/status"):
                    payload = json.dumps(self.server.splash_state.snapshot()).encode("utf-8")  # type: ignore[attr-defined]
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                body = _SPLASH_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/"


def launch_studio(
    *,
    repo_path: Path,
    port: int = 7860,
    install_root: Path | None = None,
    credentials_path: Path | None = None,
    browser_only: bool = False,
    no_open: bool = False,
    wait_pid: int = 0,
    force_console: bool = False,
    exit_on_disconnect: bool = True,
    stop_existing: Callable[[int], None] = _stop_existing_studio_on_port,
    build_runner: Callable[[Path, bool, Path], None] | None = None,
    server_spawner: Callable[..., subprocess.Popen[Any]] | None = None,
    health_waiter: Callable[[int], None] | None = None,
    window_opener: Callable[..., str] = launch_studio_window,
) -> int:
    """Start VibeBaton Studio with an immediate splash window and background startup."""
    root = (install_root or default_install_root()).resolve()
    repo = repo_path.resolve()
    cred = default_credentials_path(credentials_path).resolve()
    show_console = bool(force_console or studio_settings.load_show_console_on_launch(cred))
    log_file = studio_log_path(cred)

    splash_state = _SplashState(log_file)
    splash_server: _SplashHTTPServer | None = None
    splash_thread: threading.Thread | None = None
    icon_guard = None

    if not no_open:
        splash_server = _SplashHTTPServer(splash_state)
        splash_thread = threading.Thread(target=splash_server.serve_forever, name="studio-splash", daemon=True)
        splash_thread.start()
        mode = window_opener(splash_server.url, app_mode=not browser_only)
        if mode == "app":
            with suppress(Exception):
                from .windows_icon import start_windows_taskbar_icon_guard

                icon_guard = start_windows_taskbar_icon_guard()

    try:
        splash_state.set("stopping_old")
        if wait_pid > 0:
            _wait_pid_exit(wait_pid)
        stop_existing(port)

        if needs_web_build(root):
            splash_state.set("building_web")
            if build_runner is not None:
                build_runner(root, show_console, log_file)
            else:
                _run_web_build(root, show_console=show_console, log_file=log_file)

        splash_state.set("starting_server")
        spawner = server_spawner or _spawn_studio_server
        spawner(
            install_root=root,
            repo_path=repo,
            port=port,
            show_console=show_console,
            exit_on_disconnect=exit_on_disconnect,
            log_file=log_file,
        )
        waiter = health_waiter or _wait_for_health
        waiter(port)

        target_url = _target_studio_url(port, cred)
        splash_state.set("ready", url=target_url)
        if splash_server is not None:
            time.sleep(1.5)
        return 0
    except Exception as exc:
        splash_state.set("error", message=str(exc))
        with suppress(OSError):
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as handle:
                handle.write(f"[launcher error] {exc}\n")
        if splash_server is not None:
            time.sleep(8.0)
        return 1
    finally:
        if icon_guard is not None:
            with suppress(Exception):
                icon_guard.stop()
        if splash_server is not None:
            with suppress(Exception):
                splash_server.shutdown()
                splash_server.server_close()
        if splash_thread is not None:
            splash_thread.join(timeout=1.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Silent launcher for VibeBaton Studio")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--wait-pid", type=int, default=0)
    parser.add_argument("--console", action="store_true")
    parser.add_argument("--no-exit-on-disconnect", action="store_true")
    args = parser.parse_args(argv)
    return launch_studio(
        repo_path=Path(args.repo),
        port=args.port,
        browser_only=args.browser,
        no_open=args.no_open or args.restart,
        wait_pid=args.wait_pid,
        force_console=args.console,
        exit_on_disconnect=not args.no_exit_on_disconnect,
    )


if __name__ == "__main__":
    raise SystemExit(main())
