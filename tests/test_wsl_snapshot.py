"""在一次性小仓库中验证定向快照和跨进程合并，不启动测试执行器。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import wsl_trial_snapshot as trial
from vibebaton.git_ops import _sanitized_git_env
from vibebaton.regression_lock import STUDIO_GATE, regression_state_dir


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.git("init", "-q")
        (self.root / "tests").mkdir()
        for name in ("tests/test_old.py", "gone", "staged", "same.py", "removed"):
            (self.root / name).write_bytes(b"old")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")

    def git(self, *args, env=None):
        return subprocess.check_output(["git", *args], cwd=self.root, env=env or _sanitized_git_env())

    def test_current_files_and_private_objects(self):
        root = self.root
        self.git("mv", "tests/test_old.py", "tests/test_new.py")
        (root / "staged").write_bytes(b"staged")
        self.git("add", "staged")
        (root / "removed").unlink()
        self.git("add", "-u", "removed")
        (root / "gone").unlink()
        (root / "tests/test_new.py").write_bytes(b"import helper")
        (root / "tests/test_extra.py").touch()
        (root / "helper.py").write_bytes(b"current")
        for name in (".env.local", "tests/credentials.yaml", ".baton/logs/run.py", "__pycache__/run.pyc",
                     "metrics/aaaabbbbcccc-aaaabbbbcccc-linux.jsonl"):
            (root / name).parent.mkdir(exist_ok=True, parents=True)
            (root / name).touch()
        self.git("add", "-f", "tests/credentials.yaml", "__pycache__/run.pyc")
        index = root / ".git/index"
        before = index.read_bytes(), self.git("show-ref")
        environment = dict(os.environ)
        with trial.snapshot(root) as snap:
            def read(*args):
                return self.git(*args, env=snap.env)
            self.assertEqual(read("rev-parse", snap.sha + "^{tree}").decode().strip(), snap.tree)
            self.assertEqual(read("ls-tree", "-r", "--name-only", snap.sha).splitlines(), [
                b"helper.py", b"same.py", b"staged", b"tests/test_extra.py", b"tests/test_new.py"])
            self.assertEqual(read("show", snap.sha + ":staged"), b"staged")
            self.assertEqual(read("show", snap.sha + ":tests/test_new.py"), b"import helper")
            self.assertEqual(read("show", snap.sha + ":helper.py"), b"current")
            objects = Path(snap.env["GIT_OBJECT_DIRECTORY"])
            self.assertTrue(Path(snap.env["GIT_INDEX_FILE"]).is_file())
            self.assertFalse((root / ".git/objects" / snap.sha[:2] / snap.sha[2:]).exists())
            self.assertEqual(before, (index.read_bytes(), self.git("show-ref")))
            self.assertTrue(environment == dict(os.environ))
        self.assertFalse(objects.exists())
        self.assertEqual(before, (index.read_bytes(), self.git("show-ref")))
        self.assertTrue(environment == dict(os.environ))
        with trial.snapshot(root) as again:
            self.assertEqual(again.sha, snap.sha)

    def test_sealed_and_drift(self):
        with trial.snapshot(self.root, sealed=True) as snap:
            self.assertEqual(snap.sha, self.git("rev-parse", "HEAD").decode().strip())
            self.assertNotIn("GIT_OBJECT_DIRECTORY", snap.env)
        with self.assertRaisesRegex(RuntimeError, "变化"):
            with trial.snapshot(self.root):
                (self.root / "same.py").write_bytes(b"new")
        with self.assertRaises(RuntimeError), trial.snapshot(self.root, sealed=True):
            self.fail("封存候选不能含有改动")
        self.git("update-index", "--assume-unchanged", "same.py")
        with self.assertRaisesRegex(RuntimeError, "索引"), trial.snapshot(self.root):
            self.fail("不能接受隐藏输入")

    def test_promote_seed_backup_is_excluded(self):
        backup = self.root / ".bootstrap-runner.previous-xxxx"
        (backup / "runner").mkdir(parents=True)
        (backup / ".gitignore").write_bytes(b"*\n")
        (backup / "runner/baton.example.toml").touch()
        with trial.snapshot(self.root) as snap:
            self.assertEqual(snap.tree, self.git("rev-parse", "HEAD^{tree}").decode().strip())

        inside = self.root / "tests" / backup.name
        backup.rename(inside)
        with self.assertRaisesRegex(RuntimeError, "忽略"), trial.snapshot(self.root):
            self.fail("同名的测试依赖不能被当成项目根目录的运行产物")

    def test_ignored_dependency_is_not_silently_lost(self):
        (self.root / ".gitignore").write_bytes(b"local.py\ntests/inputs.json\n")
        for name in ("local.py", "tests/inputs.json"):
            with self.subTest(name=name):
                path = self.root / name
                path.touch()
                with self.assertRaisesRegex(RuntimeError, "忽略"), trial.snapshot(self.root):
                    self.fail("被忽略的文件可能是测试依赖")
                path.unlink()

    def test_filter_cannot_replace_current_content(self):
        (self.root / ".gitattributes").write_bytes(b"same.py filter=external\n")
        with self.assertRaisesRegex(RuntimeError, "过滤器"), trial.snapshot(self.root):
            self.fail("不能交给外部过滤器处理")

    @unittest.skipIf(os.name == "nt", "Windows 创建符号链接需要额外权限")
    def test_external_link(self):
        external = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "tests/link").symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "链接"), trial.snapshot(self.root):
            self.fail("不能复制外部内容")

    def test_ambiguous_parent_directories(self):
        other = self.root / "Tests"
        if other.exists():
            self.skipTest("文件系统不区分大小写")
        other.mkdir()
        (other / "helper.py").touch()
        with self.assertRaisesRegex(RuntimeError, "冲突"), trial.snapshot(self.root):
            self.fail("跨平台时目录会合并")


_WORKER = """
import sys, time
from pathlib import Path
from scripts.wsl_trial_snapshot import single_flight
def run():
    Path(sys.argv[1]).touch()
    deadline = time.monotonic() + 30
    while not Path("release").exists():
        if time.monotonic() > deadline:
            raise TimeoutError
        time.sleep(.02)
    return int(sys.argv[2])
sys.exit(single_flight(Path.cwd(), {"tree":"a", "command":"one"}, run))
"""


class FlightTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        subprocess.run(["git", "init", "-q"], cwd=self.root, env=_sanitized_git_env(), check=True)
        self.folder = regression_state_dir(self.root) / "targeted"
        self.identity = dict(command="one", tree="a")
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(STUDIO_GATE, None)

    def worker(self, name, code=7):
        project = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, [project / "src", project])))
        proc = subprocess.Popen([sys.executable, "-B", "-c", _WORKER, name, str(code)], cwd=self.root, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(proc.communicate, timeout=10)
        self.addCleanup(proc.kill)
        return proc

    def leader(self, name="leader", code=7):
        proc = self.worker(name, code)
        deadline = time.monotonic() + 10
        while not (self.root / name).exists():
            if proc.poll() is not None or time.monotonic() > deadline:
                self.fail("执行者未启动")
            time.sleep(.02)
        return proc

    def follower(self, name="waiting"):
        proc = self.worker(name)
        self.assertIn(b"[vibebaton]", proc.stdout.readline())
        return proc

    def test_overlap_failure_identity_and_fresh_run(self):
        leader = self.leader()
        followers = [self.follower(name) for name in ("second", "third")]
        for change in (dict(command="two"), dict(tree="b"), dict(enabled=False), dict(ticket="other")):
            self.assertEqual(trial.single_flight(self.root, self.identity | change, lambda: 3), 3)
        with patch.dict(os.environ, {STUDIO_GATE: '{"ticket":"different"}'}):
            self.assertEqual(trial.single_flight(self.root, self.identity, lambda: 4), 4)
        (self.root / "release").touch()
        for proc in [leader, *followers]:
            self.assertEqual(proc.wait(timeout=10), 7)
        self.assertFalse(any((self.root / name).exists() for name in ("second", "third")))
        self.assertEqual(trial.single_flight(self.root, self.identity, lambda: 0), 0)

    def test_dead_owner_and_altered_receipt(self):
        leader = self.leader()
        follower = self.follower()
        leader.kill()
        leader.wait(timeout=10)
        self.assertNotEqual(follower.wait(timeout=10), 0)
        self.assertFalse((self.root / "waiting").exists())
        self.assertEqual(trial.single_flight(self.root, self.identity, lambda: 8), 8)
        result = next(self.folder.glob("*/*.json"))
        self.assertEqual(json.loads(result.read_bytes())["exit_code"], 8)
        leader = self.leader("new")
        with patch.object(trial, "time") as clock:
            clock.sleep.side_effect = lambda _: self.finish(leader)
            with self.assertRaisesRegex(RuntimeError, "不匹配"):
                trial.single_flight(self.root, self.identity, self.fail)

    def finish(self, leader):
        (self.root / "release").touch()
        self.assertEqual(leader.wait(timeout=10), 7)
        for result in self.folder.glob("*/*.json"):
            result.write_bytes(result.read_bytes().replace(b'"exit_code": 7', b'"exit_code": 0'))

    def test_success_only_for_current_followers(self):
        leader = self.leader(code=0)
        follower = self.follower()
        (self.root / "release").touch()
        self.assertEqual(leader.wait(timeout=10), 0)
        self.assertEqual(follower.wait(timeout=10), 0)
        self.assertFalse((self.root / "waiting").exists())
        self.assertEqual(trial.single_flight(self.root, self.identity, lambda: 6), 6)
