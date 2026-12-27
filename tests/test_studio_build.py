import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vibebaton import studio_launcher
from vibebaton.studio_build import needs_web_build, record_web_build, web_inputs, web_packages_match


class StudioBuildTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.web = self.root / "web"
        for name in ("src/app.ts", "public/icon", "package.json", "vite.config.ts", "dist/app.js", "dist/lazy.js"):
            path = self.web / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"original")
        (self.web / "dist/index.html").write_bytes(b'<script src="./app.js?v=1"></script>')
        self.assertTrue(needs_web_build(self.root))
        record_web_build(self.root, web_inputs(self.root))

    def test_content_not_mtime_and_no_node_modules(self):
        (self.web / "node_modules").mkdir()
        (self.web / "node_modules/temp").write_bytes(b"ignored")
        for name in ("src/app.ts", "public/icon", "vite.config.ts", "dist/app.js", "dist/lazy.js"):
            path = self.web / name
            when = path.stat().st_mtime_ns
            path.write_bytes(b"modified")
            os.utime(path, ns=(when, when))
            self.assertTrue(needs_web_build(self.root), name)
            path.write_bytes(b"original")
            self.assertFalse(needs_web_build(self.root), name)
            path.unlink()
            self.assertTrue(needs_web_build(self.root), name)
            path.write_bytes(b"original")

    def test_packages_that_an_update_brings_are_installed_before_the_build(self):
        def write(name, **versions):
            packages = {f"node_modules/{key}": {"version": version} for key, version in versions.items()}
            if name == "package-lock.json":
                packages["node_modules/for-another-system"] = {"version": "1.0.0", "optional": True}
            (self.web / name).write_text(json.dumps({"packages": {"": {}, **packages}}), encoding="utf-8")

        def steps():
            done = SimpleNamespace(stdout="", returncode=0)
            with (patch.object(studio_launcher, "_which_without_curdir", return_value="npm"),
                  patch.object(studio_launcher.subprocess, "run", return_value=done) as run):
                studio_launcher._run_web_build(self.root.resolve(), show_console=False, log_file=self.root / "build.log")
            for call in run.call_args_list:
                self.assertEqual(call.kwargs["cwd"], str(self.web.resolve()))
            return [" ".join(call.args[0][1:]) for call in run.call_args_list]

        write("package-lock.json", react="19.0.0")
        self.assertEqual(steps(), ["ci", "run build"])
        (self.web / "node_modules").mkdir()
        write("node_modules/.package-lock.json", react="19.0.0")
        self.assertEqual(steps(), ["run build"])
        for update in ({"react": "19.1.0"}, {"react": "19.0.0", "sonner": "2.0.8"}):
            write("package-lock.json", **update)
            self.assertEqual(steps(), ["ci", "run build"], update)
        # A linked folder belongs to another checkout, which npm would empty.
        with patch.object(Path, "is_symlink", return_value=True):
            self.assertEqual(steps(), ["run build -- --configLoader runner"])

    def test_reject_source_change_during_build_and_missing_entry(self):
        inputs = web_inputs(self.root)
        (self.web / "src/new.ts").touch()
        with self.assertRaises(ValueError):
            record_web_build(self.root, inputs)
        self.assertTrue(needs_web_build(self.root))
        (self.web / "dist/app.js").unlink()
        with self.assertRaises(ValueError):
            record_web_build(self.root, web_inputs(self.root))

    def test_web_inputs_ignores_matching_dirs_and_packages_match_handles_nulls(self):
        env_dir = self.web / ".env.d"
        env_dir.mkdir()
        (env_dir / "local").write_bytes(b"ignored")
        self.assertFalse(needs_web_build(self.root))

        (self.web / "node_modules").mkdir()
        for payload in ('{"packages": null}', '{"packages": {"node_modules/a": null}}'):
            (self.web / "package-lock.json").write_text(payload, encoding="utf-8")
            (self.web / "node_modules/.package-lock.json").write_text(payload, encoding="utf-8")
            self.assertFalse(web_packages_match(self.web), payload)
