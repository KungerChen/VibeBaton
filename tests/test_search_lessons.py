"""Offline checks for the project-independent engineering lessons CLI."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import search_lessons as lessons

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = """# Sample

## 交互
<!-- lesson: UI-001 | 蓝色行选中后变灰 | 点击 高亮 | web/Item.tsx | UI-002 -->
- 保留运行标记。
  - 第二行包含 unique_body_text。
~~~md
## 示例
<!-- lesson: UI-001 | 示例文本 -->
~~~
<!-- lesson: UI-002 | 点击事件 | 鼠标 | web/Click.ts -->
- 只触发一次。
"""


class LessonSearchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.doc = self.root / lessons.DEFAULT_SOURCE
        self.doc.parent.mkdir()
        self.doc.write_text(SAMPLE, encoding="utf-8")
        self.index = self.doc.with_name("ENGINEERING_LESSONS_INDEX.json")

    def cli(self, *args, status=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = lessons.main(["--root", str(self.root), *args])
        self.assertEqual(result, status, err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_reproducible_metadata_only_with_crlf_and_bom(self):
        self.cli("--check", status=1)
        self.cli("--build")
        before = self.index.read_bytes()
        self.assertNotIn(b"unique_body_text", before)
        self.assertNotIn(str(self.root).encode(), before)
        self.assertEqual(len(json.loads(before)["entries"]), 2)
        self.doc.write_bytes(SAMPLE.replace("\n", "\r\n").encode("utf-8-sig"))
        self.cli("--check")
        self.cli("--build")
        self.assertEqual(self.index.read_bytes(), before)

    def test_query_limit_chinese_alias_fulltext_and_windows_paths(self):
        self.cli("--build")
        for args in (("--query", "选中就变灰了"), ("--query", "unique_body_text"),
                     ("--query", "高亮"), ("--files", "Item.tsx")):
            with self.subTest(args=args):
                out, err = self.cli(*args)
                self.assertTrue(out.startswith("UI-001 "), out)
                self.assertNotIn("unique_body_text", out)
                self.assertFalse(err)
        out, _ = self.cli("--files", r"web\Click.ts", "--query", "点击", "--limit", "1")
        self.assertIn("UI-002 ", out)
        self.assertNotIn("蓝色行", out)
        self.assertIn("未命中", self.cli("--query", "unrelated")[0])

    def test_exact_read_original_with_fenced_example_and_all_or_nothing_ids(self):
        out, _ = self.cli("--id", "ui-001", "UI-001")
        self.assertIn("关联 UI-002", out)
        self.assertTrue(out.endswith(SAMPLE[SAMPLE.index("- 保留"):SAMPLE.index("<!-- lesson: UI-002")]))
        self.assertEqual(out.count("unique_body_text"), 1)
        out, _ = self.cli("--id", "UI-002", "UI-001")
        self.assertLess(out.index("只触发一次"), out.index("保留运行标记"))
        self.assertEqual(self.cli("--id", "UI-001", "UI-003", status=1)[0], "")

    def test_missing_stale_or_corrupt_index_uses_current_source_without_writing(self):
        self.assertIn("临时", self.cli("--query", "点击")[1])
        self.assertFalse(self.index.exists())
        self.cli("--build")
        before = self.index.read_bytes()
        self.doc.write_text(SAMPLE.replace("蓝色行选中后变灰", "新标题"), encoding="utf-8")
        self.cli("--check", status=1)
        self.assertIn("新标题", self.cli("--query", "新标题")[0])
        self.assertEqual(self.index.read_bytes(), before)
        self.cli("--build")
        valid = self.index.read_text(encoding="utf-8")
        for corrupt in ("{", "null", valid.replace("新标题", "错标题"), valid.replace('"start": 5', '"start": 1')):
            self.index.write_text(corrupt, encoding="utf-8")
            self.cli("--check", status=1)
            out, err = self.cli("--id", "UI-001")
            self.assertIn("新标题", out)
            self.assertIn("临时", err)
            self.assertEqual(self.index.read_text(encoding="utf-8"), corrupt)
        with patch.object(lessons.json, "loads", side_effect=RecursionError("too deep")):
            out, err = self.cli("--id", "UI-001")
        self.assertIn("新标题", out)
        self.assertIn("临时", err)

    def test_invalid_lessons_cannot_replace_valid_index(self):
        self.cli("--build")
        before = self.index.read_bytes()
        for bad in ("<!-- lesson: UI-001 | 重复 -->\n正文", "<!-- lesson: UI-009 | 空白 -->",
                    "<!-- lesson: BAD | 编号 -->\n正文", "<!-- lesson: UI-003 | 未闭合",
                    "### 新小节\n无标记", "~~~python\npass", "<!-- lesson: UI-003 | 越界 | x | ../a -->\n内容",
                    "<!-- lesson: UI-003 | 私有 | x | C:/a -->\n内容",
                    "<!-- lesson: UI-003 | 关联 | x | a | UI-004 -->\n内容"):
            self.doc.write_text(SAMPLE + bad, encoding="utf-8")
            self.cli("--build", status=1)
            self.assertEqual(self.index.read_bytes(), before)
        with self.assertRaises(ValueError):
            lessons.parse(["## 空库"])

    def test_failed_atomic_replace_preserves_previous_index_and_cleans_up(self):
        self.cli("--build")
        before = self.index.read_bytes()
        self.doc.write_text(SAMPLE.replace("点击", "双击"), encoding="utf-8")
        with patch.object(lessons.os, "replace", side_effect=PermissionError("locked")):
            self.cli("--build", status=1)
        self.assertEqual(self.index.read_bytes(), before)
        self.assertEqual(set(self.index.parent.iterdir()), {self.doc, self.index})

    def test_external_project_custom_source_and_root_boundary(self):
        self.doc.rename(self.root / "经验.md")
        command = [sys.executable, "-I", "-B", str(ROOT / "scripts/search_lessons.py")]

        def run(*args):
            return subprocess.run([*command, *args], cwd=self.root, capture_output=True,
                                  encoding="utf-8", timeout=20)

        result = run("--source", "经验.md", "--build")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "经验_INDEX.json").is_file())
        self.assertIn("变灰", run("--source", "经验.md", "--query", "高亮").stdout)
        self.assertFalse(self.index.exists())
        for args in (("--source", "../x.md", "--build"), ("--limit", "0", "--query", "x"),
                     ("--build", "--query", "x"), ()):
            self.assertEqual(run(*args).returncode, 2)

    def test_cli_uses_utf8_for_both_pipes_under_cp936(self):
        for args, status, expected in ((["--build"], 0, "已生成"), (["--id", "BAD-001"], 1, "找不到")):
            result = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts/search_lessons.py"), *args],
                cwd=self.root, env=dict(os.environ, PYTHONIOENCODING="cp936"),
                capture_output=True, encoding="utf-8", timeout=20,
            )
            self.assertEqual(result.returncode, status)
            self.assertIn(expected, result.stderr if status else result.stdout)

    def test_repository_index_and_real_queries(self):
        document = ROOT / lessons.DEFAULT_SOURCE
        self.assertTrue(document.is_file())
        with redirect_stdout(StringIO()):
            self.assertEqual(lessons.main(["--root", str(ROOT), "--check"]), 0)
        lines = document.read_text(encoding="utf-8").split("\n")
        entries = lessons.parse(lines)
        for query, files, key in (("Windows 门禁 超时 路径", ["src/vibebaton/gates.py"], "WIN-001"),
                                  ("选中就变灰了", [], "UI-010"), ("WinError 32", [], "DATA-003"),
                                  ("83 GB 内存", [], "TEST-005")):
            with self.subTest(query=query):
                self.assertEqual(lessons.rank(entries, lines, query, files)[0]["id"], key)
