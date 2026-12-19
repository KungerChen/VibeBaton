"""Checks for the per-phase code volume gate."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import gzip
from io import StringIO
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts import size_budget

GIT_IDENTITY = ["-c", "user.name=test", "-c", "user.email=test@example.com"]


def numbered_lines(count: int) -> str:
    return "".join(f"line {index}\n" for index in range(count))


class SizeBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q", "-b", "main")
        self.write({"src/vibebaton/core.py": 10, "tests/test_core.py": 10, "docs/notes.md": 10})
        self.commit("base")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.repo), *GIT_IDENTITY, *args], check=True, capture_output=True)

    def write(self, files: dict[str, int]) -> None:
        for name, count in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(numbered_lines(count), encoding="utf-8")

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def run_gate(self, *args: str) -> tuple[int, str]:
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            code = size_budget.main(["--repo", str(self.repo), *args])
        return code, output.getvalue()

    def test_production_plus_test_growth_is_capped_at_zero_by_default(self) -> None:
        self.write({"src/vibebaton/core.py": 15, "tests/test_core.py": 5})
        code, output = self.run_gate()
        self.assertEqual(code, 0, output)
        self.assertIn("生产代码 10 → 15（+5）", output)
        self.assertIn("合计 20 → 20（+0）", output)

        self.write({"tests/test_core.py": 6})
        code, output = self.run_gate()
        self.assertEqual(code, 1, output)
        self.assertIn("生产加测试净增 +1 行，超过预算 0 行", output)

    def test_docs_other_folders_and_ignored_files_are_not_counted(self) -> None:
        (self.repo / ".gitignore").write_text("build.log\n", encoding="utf-8")
        self.write({"docs/notes.md": 500, "scripts/tool.py": 500, "src/vibebaton/build.log": 500})
        code, output = self.run_gate()
        self.assertEqual(code, 0, output)
        self.assertIn("合计 20 → 20（+0）", output)

    def test_untracked_files_count_and_web_tests_count_as_tests(self) -> None:
        self.write({"web/src/App.tsx": 4, "web/src/App.test.tsx": 6, "web/src/testSupport/dom.ts": 3})
        code, output = self.run_gate("--max-net-total", "100")
        self.assertEqual(code, 0, output)
        self.assertIn("生产代码 10 → 14（+4）", output)
        self.assertIn("测试代码 10 → 19（+9）", output)

    def test_production_budget_can_be_tighter_than_the_total(self) -> None:
        self.write({"src/vibebaton/core.py": 15, "tests/test_core.py": 0})
        self.assertEqual(self.run_gate()[0], 0)
        code, output = self.run_gate("--max-net-production", "0")
        self.assertEqual(code, 1, output)
        self.assertIn("生产代码净增 +5 行，超过预算 0 行", output)

    def test_production_files_may_not_cross_the_line_limit(self) -> None:
        self.write({"src/vibebaton/legacy.py": 1600, "web/src/edge.ts": 1500})
        self.commit("existing large files")
        self.write({
            "src/vibebaton/legacy.py": 1700, "web/src/edge.ts": 1501,
            "web/src/new.ts": 1501, "tests/test_big.py": 3000,
        })
        code, output = self.run_gate("--max-net-total", "100000")
        self.assertEqual(code, 1, output)
        self.assertIn("web/src/edge.ts 有 1,501 行，超过单文件上限 1,500 行", output)
        self.assertIn("web/src/new.ts 有 1,501 行", output)
        self.assertNotIn("legacy.py 有", output)
        self.assertNotIn("test_big.py", output)

    def test_listed_monoliths_have_their_own_growth_cap(self) -> None:
        self.write({"src/vibebaton/engine.py": 300})
        self.commit("engine")
        self.write({"src/vibebaton/engine.py": 500})
        self.assertEqual(self.run_gate("--max-net-total", "100000")[0], 0)

        self.write({"src/vibebaton/engine.py": 501})
        code, output = self.run_gate("--max-net-total", "100000")
        self.assertEqual(code, 1, output)
        self.assertIn("src/vibebaton/engine.py 净增 +201 行，超过上限 200 行", output)
        relaxed = self.run_gate("--max-net-total", "100000", "--file-growth", "src/vibebaton/engine.py=300")
        self.assertEqual(relaxed[0], 0, relaxed[1])

    def test_bundle_budget_reads_the_built_main_chunk(self) -> None:
        code, output = self.run_gate("--max-bundle-gzip", "1000")
        self.assertEqual(code, 1, output)
        self.assertIn("找不到 web/dist/assets/index-*.js", output)

        chunk = self.repo / "web" / "dist" / "assets" / "index-abc123.js"
        chunk.parent.mkdir(parents=True)
        chunk.write_bytes(b"console.log('x');\n" * 200)
        size = len(gzip.compress(chunk.read_bytes(), compresslevel=9))
        code, output = self.run_gate("--max-bundle-gzip", str(size))
        self.assertEqual(code, 0, output)
        code, output = self.run_gate("--max-bundle-gzip", str(size - 1))
        self.assertEqual(code, 1, output)
        self.assertIn(f"首屏主包 gzip {size:,} 字节，超过预算 {size - 1:,} 字节", output)

    def test_default_base_is_the_fork_point_from_main(self) -> None:
        self.git("checkout", "-q", "-b", "phase")
        self.write({"src/vibebaton/core.py": 11})
        self.commit("phase work")
        self.git("checkout", "-q", "main")
        self.write({"src/vibebaton/other.py": 50})
        self.commit("main moved on")
        self.git("checkout", "-q", "phase")
        code, output = self.run_gate()
        self.assertEqual(code, 1, output)
        self.assertIn("生产加测试净增 +1 行", output)

    def test_unknown_base_is_an_error_not_a_pass(self) -> None:
        code, output = self.run_gate("--base", "no-such-revision")
        self.assertEqual(code, 2, output)
        self.assertIn("体量检查出错", output)


if __name__ == "__main__":
    unittest.main()
