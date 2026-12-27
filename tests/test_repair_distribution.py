"""AC36: compare real source, wheel and promoted runner in isolated interpreters."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = {
    "task_review": "l2_codex_orchestrator.md",
    "milestone_review": "l1_milestone_reviewer.md",
    "worker": "l3_dsh_worker.md",
}


def probe(import_root: Path, resources: Path, project: Path) -> None:
    # Run with -I -S so neither PYTHONPATH nor editable installs can supply code.
    sys.path.insert(0, str(import_root))
    from vibebaton import engine
    from vibebaton.config import RoleConfig
    from vibebaton.review_repair import Contract, NodeKey, require_contract
    from vibebaton.schemas import SchemaValidationError

    check = unittest.TestCase()
    check.assertEqual(Path(engine.__file__).resolve(), import_root / "vibebaton/engine.py")
    check.assertEqual(engine.RESOURCE_ROOT, resources)
    check.assertEqual(require_contract({}), Contract.LEGACY)
    check.assertEqual(require_contract({"repair_contract": 1}), Contract.V1)
    for version in (2, "1", True):
        with check.assertRaisesRegex(SchemaValidationError, "repair_contract: unknown"):
            require_contract({"repair_contract": version})

    prompts = project / "prompts"
    prompts.mkdir(parents=True)
    runner = engine.OrchestrationEngine.__new__(engine.OrchestrationEngine)
    runner.repo_path = project
    runner.package_root = resources
    snapshots = {}
    runner.store = SimpleNamespace(unattended_snapshot=snapshots.get)
    digests = {}
    for kind, legacy in TEMPLATES.items():
        name = f"repair_v1_{kind}.md"
        path = f"prompts/{name}"
        role = RoleConfig("milestone_reviewer", "", "", f"prompts/{legacy}")
        cfg = SimpleNamespace(roles={role.name: role})
        (prompts / legacy).write_text("legacy only", encoding="utf8")
        check.assertEqual(runner._load_prompt_template(role), "legacy only")

        def load():
            if kind == "worker":
                return runner._load_prompt_template(RoleConfig("repair", "", "", path))
            node = NodeKey("run", kind.removesuffix("_review"), "T1" if kind == "task_review" else "M1")
            selected, text = runner._review_template(node, cfg, role.name)
            check.assertEqual(selected, path)
            return text

        text = load()
        check.assertTrue(text.strip(), path)
        digests[kind] = hashlib.sha256(text.encode()).hexdigest()
        snapshots["run"] = {"enabled": True}
        marked = load()
        if kind == "milestone_review":
            check.assertTrue(marked.startswith(text))
            check.assertIn("changes_rfc", marked[len(text):])
        else:
            check.assertEqual(marked, text)
        snapshots.clear()
        override = prompts / name
        override.write_text(f"project {kind}", encoding="utf8")
        check.assertEqual(load(), f"project {kind}")
        override.unlink()
        runner.package_root = project / "empty"
        if kind == "worker":
            check.assertEqual(load(), "")
        else:
            with check.assertRaisesRegex(ValueError, "Missing or empty review template"):
                load()
        runner.package_root = resources
        check.assertEqual(load(), text)
    print(json.dumps(digests))


class RepairDistributionTests(unittest.TestCase):
    def test_offline_distribution(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        home = tmp / "home"
        home.mkdir()
        env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), APPDATA=str(home),
                   LOCALAPPDATA=str(home), XDG_CACHE_HOME=str(home), XDG_CONFIG_HOME=str(home),
                   TEMP=str(tmp), TMP=str(tmp), TMPDIR=str(tmp), PIP_CONFIG_FILE=os.devnull)

        def run(*args, cwd=tmp):
            result = subprocess.run([sys.executable, "-I", "-B", *args], cwd=cwd, env=env,
                                    capture_output=True, text=True, errors="replace")
            if result.returncode:
                self.fail(f"{args} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
            return result.stdout

        # Keep setuptools' build and egg-info output out of both checkout and seed.
        build = tmp / "build-src"
        build.mkdir()
        for directory in ("src", "presets", "prompts", "scripts"):
            shutil.copytree(ROOT / directory, build / directory, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
        for name in ("pyproject.toml", "LICENSE", "README.md", "baton.example.toml", "conftest.py"):
            shutil.copy2(ROOT / name, build / name)
        build_proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", "from setuptools.build_meta import build_wheel; build_wheel('dist')"],
            cwd=build, env=env, capture_output=True, text=True, errors="replace",
        )
        self.assertEqual(build_proc.returncode, 0, f"{build_proc.stdout}\n{build_proc.stderr}")
        self.assertNotIn("SetuptoolsDeprecationWarning", build_proc.stderr)
        wheel, = (build / "dist").glob("vibebaton-*.whl")
        with zipfile.ZipFile(wheel) as zf:
            names = zf.namelist()
        self.assertFalse(any(n.endswith("conftest.py") for n in names), f"conftest.py bundled in wheel: {names}")
        target = tmp / "installed"
        run("-m", "pip", "--isolated", "--disable-pip-version-check", "install", "--no-index",
            "--no-deps", "--no-cache-dir", "--no-compile", "--target", target, wheel)
        self.assertFalse((target / "vibebaton/_assets/conftest.py").exists())

        scripts = target / "vibebaton/_assets/scripts"
        self.assertIn("--standalone", run("-S", scripts / "run_wsl_regression.py", "--standalone", "--help"))
        self.assertIn("--no-retry", run("-S", scripts / "run_tests_parallel.py", "--help"))
        for name in ("wsl_trial_snapshot", "wsl_trial_discovery", "wsl_trial_targeted", "regression_discovery"):
            self.assertEqual((scripts / f"{name}.py").read_bytes(), (ROOT / f"scripts/{name}.py").read_bytes())
        seed = tmp / "seed"
        run("-S", "-c", "import sys; sys.path.insert(0, sys.argv.pop(1)); "
            "from vibebaton.cli import main; sys.exit(main())", ROOT / "src", "promote-seed", "--dest", seed)
        expected = {}
        for kind in TEMPLATES:
            base = ROOT / "src/vibebaton" if kind == "worker" else ROOT
            text = (base / f"prompts/repair_v1_{kind}.md").read_text(encoding="utf8")
            expected[kind] = hashlib.sha256(text.encode()).hexdigest()
        for label, imports, assets in (
            ("source", ROOT / "src", ROOT),
            ("wheel", target, target / "vibebaton/_assets"),
            ("seed", seed / "src", seed),
        ):
            with self.subTest(origin=label):
                output = run("-S", Path(__file__).resolve(), imports, assets, tmp / label / "project")
                self.assertEqual(json.loads(output), expected)


class MissingWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_worker_stops_before_dispatch(self):
        from tests.test_repair_scope import ScopedEngineTests
        from vibebaton.engine import RepairStopped

        harness = ScopedEngineTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        harness.start_run()
        harness.engine.package_root = harness.repo / "empty"
        prompts = harness.repo / "prompts"
        prompts.mkdir()
        (prompts / "l3_dsh_worker.md").write_text("legacy only", encoding="utf8")
        before = harness.store.get_repair_state(harness.node)
        with self.assertRaisesRegex(RepairStopped, "missing_repair_template"):
            await harness.run_repair()
        harness.cli.assert_not_called()
        self.assertEqual(harness.store.get_repair_state(harness.node), before)
        self.assertEqual(harness.events("role_completed"), [])


if __name__ == "__main__":
    probe(*map(Path, sys.argv[1:]))
