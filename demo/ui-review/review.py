"""UI 审核页：左边逐条清单，右边是真实的 Studio（目前的项目与优化后的分支各一套真实后端）。

用法（在本目录）：python review.py            打开 http://127.0.0.1:7880
首次运行会导出旧版源码并构建两份前端。每个场景用到时才启动，数据都在 ../VibeBaton-small-defects-run/ 里，不碰真实项目。
"""
import argparse, io, json, os, shutil, subprocess, sys, tarfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
NEW_ROOT = HERE.parents[1]
RUN = NEW_ROOT.parent / "VibeBaton-small-defects-run"  # 放在仓库外，测试工具会拒绝目录里的未跟踪文件
BASE = "db786cd3"  # 目前的项目：2026-12-23 的 main
OLD_ROOT = RUN / f"src-{BASE}"
SCENES = ["fresh", "blueprint", "running", "waiting", "two", "failed", "ready", "paused"]
FILES = {"/": ("shell.html", "text/html"), "/items.js": ("items.js", "text/javascript"), "/shell.js": ("shell.js", "text/javascript"), "/shell.css": ("shell.css", "text/css"), "/marks.js": ("marks.js", "text/javascript"), "/all": ("shell.html", "text/html")}
HIDDEN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
lock = threading.RLock()
live: dict[tuple[str, str], subprocess.Popen] = {}


def port_of(version, scene):
    return (7881 if version == "old" else 7891) + SCENES.index(scene)


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=demo", "-c", "user.email=demo@example.invalid", *args], check=True, capture_output=True, **HIDDEN)


def build(root, name):
    out = RUN / f"dist-{name}"
    subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--configLoader", "runner", "--outDir", str(out), "--emptyOutDir", "--logLevel", "error"], cwd=root / "web", check=True, **HIDDEN)
    shutil.copy(HERE / "boot.js", out / "demo-boot.js")
    index = out / "index.html"
    index.write_text(index.read_text(encoding="utf-8").replace("<head>", '<head><script src="./demo-boot.js"></script>', 1), encoding="utf-8")


def prepare(rebuild):
    RUN.mkdir(exist_ok=True)
    second = RUN / "second-project"  # 用来试切换项目
    if not (second / ".git").is_dir():
        second.mkdir(exist_ok=True)
        git(second, "init", "-q", "-b", "main"); git(second, "commit", "-q", "--allow-empty", "-m", "init")
    if not OLD_ROOT.is_dir():
        data = subprocess.run(["git", "archive", BASE, "src", "tests", "presets", "web", "baton.example.toml", "docs"], cwd=NEW_ROOT, check=True, capture_output=True, **HIDDEN).stdout
        tarfile.open(fileobj=io.BytesIO(data)).extractall(OLD_ROOT, filter="data")
    if not (RUN / "dist-old/demo-boot.js").is_file():
        # 旧版源码借用新版的依赖目录，构建完就断开联接。
        link = OLD_ROOT / "web/node_modules"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str((NEW_ROOT / "web/node_modules").resolve())], check=True, capture_output=True, **HIDDEN)
        try:
            build(OLD_ROOT, "old")
        finally:
            os.rmdir(link)
    if rebuild or not (RUN / "dist-new/demo-boot.js").is_file():
        build(NEW_ROOT, "new")
    for name in ("old", "new"): shutil.copy(HERE / "boot.js", RUN / f"dist-{name}/demo-boot.js")


def stop(key):
    child = live.pop(key, None)
    if child and child.poll() is None:
        child.kill(); child.wait()


def save_lineup(port, confirmed):
    """预存一个阵容，用来试「删除后撤销」。"""
    base = f"http://127.0.0.1:{port}/api/"
    roles = json.load(urllib.request.urlopen(base + "config/roles", timeout=20))["roles"]
    body = {"name": "日常阵容", "roles": {k: v["provider"] for k, v in roles.items()}, "model_overrides": {k: v["model"] for k, v in roles.items()}}
    urllib.request.urlopen(urllib.request.Request(base + "lineup-profiles", json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=20).read()
    if confirmed:  # 已确认过阵容，发车不再被首次确认挡住
        body = {"roles": body["roles"], "model_overrides": body["model_overrides"], "profile_id": None, "profile_name": None}
        urllib.request.urlopen(urllib.request.Request(base + "lineup-profiles/last-used", json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=20).read()


def start(version, scene, fresh=False):
    key = (version, scene)
    with lock:
        child, run_dir, port = live.get(key), RUN / f"{version}-{scene}", port_of(version, scene)
        if fresh or not (child and child.poll() is None):
            stop(key)
            new_data = not (run_dir / "server.json").is_file()
            if fresh or new_data:
                shutil.rmtree(run_dir, onexc=lambda f, p, e: (os.chmod(p, 0o700), f(p))) if run_dir.exists() else None
                run_dir.mkdir(parents=True)
            root = OLD_ROOT if version == "old" else NEW_ROOT
            log = open(RUN / f"{version}-{scene}.log", "w", encoding="utf-8")
            live[key] = child = subprocess.Popen(
                [sys.executable, str(HERE / "serve.py"), str(root), str(RUN / f"dist-{version}"), str(port), str(run_dir), scene],
                stdin=subprocess.PIPE, stdout=log, stderr=log, env={**os.environ, "VB_REVIEW_PIPE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}, **HIDDEN)
            deadline = time.time() + 45
            while True:
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1).read(); break
                except OSError:
                    if child.poll() is not None or time.time() > deadline:
                        raise RuntimeError(f"场景没有启动成功，日志在 {log.name}")
                    time.sleep(.15)
            if fresh or new_data:
                save_lineup(port, scene == "blueprint")
                if scene == "blueprint":  # 停在另一个分支上，还有一处没提交
                    repo = run_dir / "invoice-studio"
                    git(repo, "switch", "-q", "-c", "feature/print"); git(repo, "commit", "-q", "--allow-empty", "-m", "print layout")
                    act("dirty", version, scene)
        runs = json.loads((run_dir / "server.json").read_text(encoding="utf-8"))["runs"]
        return {"origin": f"http://127.0.0.1:{port}", "runs": runs}


def act(action, version, scene):
    key, run_dir = (version, scene), RUN / f"{version}-{scene}"
    if action == "open": return start(version, scene)
    if action == "reset": return start(version, scene, fresh=True)
    if action == "disconnect":
        with lock: stop(key)
        return {}
    if action == "advance":
        start(version, scene); live[key].stdin.write(b"advance\n"); live[key].stdin.flush(); return {}
    if action in ("dirty", "clean"):
        start(version, scene)
        readme = run_dir / "invoice-studio/README.md"
        text = readme.read_text(encoding="utf-8").replace("\n还没提交的一行。\n", "")
        readme.write_text(text + ("\n还没提交的一行。\n" if action == "dirty" else ""), encoding="utf-8", newline="\n")
        return {}
    raise ValueError(action)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def reply(self, code, body, kind="application/json"):
        body = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", f"{kind}; charset=utf-8"); self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        shot = RUN / "shots" / Path(path).name  # 对照图由 shots.mjs 生成
        if path.startswith("/shots/") and shot.is_file(): return self.reply(200, shot.read_bytes(), "image/webp")
        found = FILES.get(path)
        self.reply(200, (HERE / found[0]).read_bytes(), found[1]) if found else self.reply(404, {"error": "not found"})

    def do_POST(self):
        # 只接受审核页自己的请求
        if self.headers.get("Origin") not in (None, f"http://{self.headers.get('Host')}") or self.headers.get("Content-Type") != "application/json":
            return self.reply(403, {"error": "forbidden"})
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["version"] in ("old", "new") and body["scene"] in SCENES
            self.reply(200, act(body["action"], body["version"], body["scene"]))
        except Exception as error:
            self.reply(500, {"error": str(error)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(); parser.add_argument("--rebuild", action="store_true"); parser.add_argument("--port", type=int, default=7880)
    args = parser.parse_args()
    prepare(args.rebuild)
    print(f"审核页：http://127.0.0.1:{args.port}", flush=True)
    try:
        ThreadingHTTPServer.request_queue_size = 128  # 默认只排 5 个，几个场景同时打开会被拒连
        ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
    finally:
        for key in list(live): stop(key)
