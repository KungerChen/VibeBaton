import os
import tempfile
import unittest
from pathlib import Path

from vibebaton.studio_build import needs_web_build, record_web_build, web_inputs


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

    def test_reject_source_change_during_build_and_missing_entry(self):
        inputs = web_inputs(self.root)
        (self.web / "src/new.ts").touch()
        with self.assertRaises(ValueError):
            record_web_build(self.root, inputs)
        self.assertTrue(needs_web_build(self.root))
        (self.web / "dist/app.js").unlink()
        with self.assertRaises(ValueError):
            record_web_build(self.root, web_inputs(self.root))
