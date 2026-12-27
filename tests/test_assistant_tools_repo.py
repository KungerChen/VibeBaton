"""Tests for the read-only repository tools used by the Studio assistant."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from vibebaton import assistant_tools_repo
from vibebaton.assistant_boundaries import (
    BOUNDARY_CREDENTIALS,
    BOUNDARY_ENGINE_STATE,
    BOUNDARY_OUTSIDE_WORKSPACE,
)
from vibebaton.assistant_tools import REGISTRY, ToolContext, call_tool
from vibebaton.assistant_tools_repo import TOOLS
from vibebaton.config import parse_config_dict
from vibebaton.db import StateStore


def make_context(repo: Path) -> ToolContext:
    return ToolContext(
        store=Mock(spec_set=StateStore),
        repo_root=repo,
        config=parse_config_dict({}),
        view={},
    )


class TestRepositoryTools(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.directory / "repo"
        self.repo.mkdir()
        self.context = make_context(self.repo)

    def write(self, relative: str, text: str) -> Path:
        target = self.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def test_repository_tools_are_registered_on_import(self) -> None:
        for name in ("list_repo_files", "search_repo_code", "read_repo_file", "get_git_summary"):
            with self.subTest(name=name):
                self.assertIn(name, REGISTRY)
                self.assertIs(REGISTRY[name], TOOLS[name])
                self.assertIs(assistant_tools_repo.TOOLS[name].handler, REGISTRY[name].handler)

    def test_read_repo_file_pages_from_the_header_to_line_1200(self) -> None:
        self.write("large.txt", "".join(f"line {number}\n" for number in range(1, 1201)))

        first = call_tool("read_repo_file", self.context, {"path": "large.txt"})

        self.assertTrue(first.ok)
        self.assertEqual(first.data["total_lines"], 1200)
        self.assertEqual(first.data["start_line"], 1)
        self.assertEqual(first.data["line_count"], 400)
        self.assertEqual(first.data["next_start_line"], 401)
        self.assertIn("1200 total lines", first.data["content"])
        self.assertIn("next start line: 401", first.data["content"])
        self.assertEqual(first.data["header"], first.data["content"].splitlines()[0])
        self.assertIn("401", first.truncated)

        lines = first.data["content"].splitlines()[1:]
        next_start = first.data["next_start_line"]
        pages = 1
        while next_start is not None:
            page = call_tool("read_repo_file", self.context, {
                "path": "large.txt",
                "start_line": next_start,
            })
            self.assertTrue(page.ok)
            self.assertEqual(page.data["start_line"], next_start)
            lines.extend(page.data["content"].splitlines()[1:])
            next_start = page.data["next_start_line"]
            pages += 1

        self.assertEqual(pages, 3)
        self.assertEqual(len(lines), 1200)
        self.assertEqual(lines[0], "line 1")
        self.assertEqual(lines[-1], "line 1200")

    def test_read_repo_file_counts_lines_by_text_file_terminators(self) -> None:
        lines = [f"line {number}" for number in range(1, 1201)]
        lines[0] = "line 1\x0cstill line 1"
        self.write("formfeed.txt", "".join(f"{line}\n" for line in lines))

        first = call_tool("read_repo_file", self.context, {"path": "formfeed.txt"})

        self.assertTrue(first.ok)
        self.assertEqual(first.data["total_lines"], 1200)
        self.assertEqual(first.data["next_start_line"], 401)
        self.assertEqual(first.data["line_count"], 400)
        first_body = first.data["content"].split("\n")[1:]
        self.assertEqual(first_body[0], "line 1\x0cstill line 1")
        self.assertEqual(len(first_body), 400)

        second = call_tool("read_repo_file", self.context, {
            "path": "formfeed.txt",
            "start_line": 401,
        })

        self.assertTrue(second.ok)
        second_body = second.data["content"].split("\n")[1:]
        self.assertEqual(second_body[0], "line 401")
        self.assertEqual(len(second_body), 400)

    def test_read_repo_file_marks_an_over_long_line_as_truncated(self) -> None:
        long_line = "x" * 10_000
        self.write("long.txt", f"before\n{long_line}\nafter\n")

        result = call_tool("read_repo_file", self.context, {"path": "long.txt"})

        self.assertTrue(result.ok)
        self.assertEqual(result.data["total_lines"], 3)
        self.assertEqual(result.data["truncated_lines"], 1)
        self.assertIsNotNone(result.truncated)
        self.assertIn("truncated", result.truncated)
        content_lines = result.data["content"].splitlines()
        self.assertEqual(content_lines[1], "before")
        self.assertIn("truncated", content_lines[2].lower())
        self.assertEqual(content_lines[3], "after")
        self.assertNotIn(long_line, result.data["content"])
        self.assertLess(len(content_lines[2].encode("utf-8")), len(long_line))

    def test_read_repo_file_refuses_excluded_binary_and_outside_paths(self) -> None:
        self.write(".env", "TOKEN=value")
        self.write("keys/server.pem", "certificate")
        self.write("keys/id_ed25519", "not actually a key")
        (self.repo / "blob.bin").write_bytes(b"text\0binary")
        (self.repo / "late-binary.bin").write_bytes(b"text\n" + b"x" * 9000 + b"\x00binary")
        outside = self.directory / "outside.txt"
        outside.write_text("outside", encoding="utf-8")

        for path in (
            ".env", "keys/server.pem", "keys/id_ed25519", "blob.bin",
            "late-binary.bin", "../outside.txt", str(outside),
        ):
            with self.subTest(path=path):
                result = call_tool("read_repo_file", self.context, {"path": path})
                self.assertFalse(result.ok)
                self.assertIn("reason", result.data)

    def test_read_repo_file_rejections_carry_the_boundary_code_for_their_category(self) -> None:
        self.write(".baton/state.sqlite", "secret")
        self.write(".baton/id_ed25519", "not actually a key")
        self.write(".env", "TOKEN=value")
        self.write(".git/config", "secret")
        self.write(".git/id_ed25519", "not actually a key")
        self.write("keys/server.pem", "certificate")
        self.write("keys/id_ed25519", "not actually a key")
        self.write("node_modules/pkg/id_rsa", "not actually a key")
        self.write("credentials.json", '{"token": "secret"}')
        self.write("config/credentials.json", '{"token": "secret"}')
        self.write("docs/deep/credentials.json", '{"token": "secret"}')
        self.write("README.md", "guide")
        outside = self.directory / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        outside_key = self.directory / "id_rsa"
        outside_key.write_text("not actually a key", encoding="utf-8")

        for path, code in (
            (".baton/state.sqlite", BOUNDARY_ENGINE_STATE),
            (".baton/id_ed25519", BOUNDARY_ENGINE_STATE),
            (".env", BOUNDARY_CREDENTIALS),
            ("keys/server.pem", BOUNDARY_CREDENTIALS),
            ("keys/id_ed25519", BOUNDARY_CREDENTIALS),
            ("credentials.json", BOUNDARY_CREDENTIALS),
            ("config/credentials.json", BOUNDARY_CREDENTIALS),
            ("docs/deep/credentials.json", BOUNDARY_CREDENTIALS),
            (".git/id_ed25519", None),
            ("node_modules/pkg/id_rsa", None),
            ("../outside.txt", BOUNDARY_OUTSIDE_WORKSPACE),
            ("../id_rsa", BOUNDARY_OUTSIDE_WORKSPACE),
            (str(outside), BOUNDARY_OUTSIDE_WORKSPACE),
            (str(outside_key), BOUNDARY_OUTSIDE_WORKSPACE),
            ("README.md:stream", None),
            (".git/config:stream", None),
            (".env:stream", BOUNDARY_CREDENTIALS),
            (".baton/state.sqlite:stream", BOUNDARY_ENGINE_STATE),
        ):
            with self.subTest(path=path):
                result = call_tool("read_repo_file", self.context, {"path": path})
                self.assertFalse(result.ok)
                self.assertEqual(result.code, code)
                self.assertIn("reason", result.data)

    def test_stream_names_keep_the_shared_reason_text(self) -> None:
        self.write("README.md", "guide")
        self.write(".git/config", "secret")
        self.write(".baton/state.sqlite", "secret")
        self.write(".env", "TOKEN=value")

        for path in (
            "README.md:stream", ".git/config:stream",
            ".baton/state.sqlite:stream", ".env:stream",
        ):
            with self.subTest(path=path):
                result = call_tool("read_repo_file", self.context, {"path": path})
                self.assertFalse(result.ok)
                self.assertEqual(
                    result.data["reason"],
                    "Use a relative repository path without a drive or stream name.",
                )

    def test_git_and_node_modules_rejections_carry_no_code(self) -> None:
        self.write(".git/config", "secret")
        self.write("web/node_modules/pkg/index.js", "secret")

        for path in (".git/config", "web/node_modules/pkg/index.js"):
            with self.subTest(path=path):
                result = call_tool("read_repo_file", self.context, {"path": path})
                self.assertFalse(result.ok)
                self.assertIsNone(result.code)

    def test_credentials_json_is_refused_by_name_across_repository_tools(self) -> None:
        self.write("credentials.json", "needle secret")
        self.write("config/credentials.json", "needle secret")
        self.write("README.md", "guide")

        for path in ("credentials.json", "config/credentials.json"):
            with self.subTest(path=path):
                read = call_tool("read_repo_file", self.context, {"path": path})
                self.assertFalse(read.ok)
                self.assertEqual(read.code, BOUNDARY_CREDENTIALS)
                search = call_tool("search_repo_code", self.context, {"query": "needle", "path": path})
                self.assertFalse(search.ok)
                self.assertEqual(search.code, BOUNDARY_CREDENTIALS)
                listed = call_tool("list_repo_files", self.context, {"path": path})
                self.assertFalse(listed.ok)
                self.assertEqual(listed.code, BOUNDARY_CREDENTIALS)

        listing = call_tool("list_repo_files", self.context, {})
        self.assertTrue(listing.ok)
        self.assertFalse(any("credentials.json" in entry for entry in listing.data["entries"]))
        nested = call_tool("list_repo_files", self.context, {"path": "config"})
        self.assertTrue(nested.ok)
        self.assertEqual(nested.data["entries"], [])

        search = call_tool("search_repo_code", self.context, {"query": "needle"})
        self.assertTrue(search.ok)
        self.assertEqual(search.data["total"], 0)

    def test_list_repo_files_skips_excluded_and_binary_entries(self) -> None:
        self.write("README.md", "guide")
        self.write("src/app.py", "print('hi')")
        self.write(".env", "secret")
        self.write("keys/server.pem", "secret")
        self.write("keys/id_ed25519", "not actually a key")
        self.write("web/node_modules/pkg/index.js", "secret")
        self.write(".baton/state.sqlite", "secret")
        self.write(".git/config", "secret")
        (self.repo / "blob.bin").write_bytes(b"text\0binary")

        result = call_tool("list_repo_files", self.context, {})

        self.assertTrue(result.ok)
        entries = result.data["entries"]
        self.assertEqual(result.data["total"], len(entries))
        self.assertIn("README.md", entries)
        self.assertIn("src/", entries)
        self.assertIn("web/", entries)
        for blocked in (
            ".env", ".git", ".baton", "node_modules",
            "id_ed25519", "server.pem", "blob.bin",
        ):
            with self.subTest(blocked=blocked):
                self.assertFalse(any(blocked in entry for entry in entries))

        nested = call_tool("list_repo_files", self.context, {"path": "keys"})
        self.assertTrue(nested.ok)
        self.assertEqual(nested.data["entries"], [])

    def test_list_repo_files_pages_a_large_directory(self) -> None:
        for number in range(205):
            self.write(f"files/file-{number:03}.txt", "content")

        first = call_tool("list_repo_files", self.context, {"path": "files"})
        second = call_tool("list_repo_files", self.context, {"path": "files", "page": 2})

        self.assertTrue(first.ok)
        self.assertEqual(first.data["total"], 205)
        self.assertEqual(len(first.data["entries"]), 200)
        self.assertEqual(first.data["next_page"], 2)
        self.assertTrue(second.ok)
        self.assertEqual(len(second.data["entries"]), 5)
        self.assertIsNone(second.data["next_page"])

    def test_search_repo_code_pages_100_hits_and_skips_excluded_paths(self) -> None:
        self.write("src/many.txt", "".join(f"needle {number}\n" for number in range(1, 251)))
        self.write(".env", "needle=1")
        self.write("config/.env.local", "needle=1")
        self.write("keys/id_rsa", "needle")
        self.write("keys/id_ed25519", "needle harmless")
        self.write("keys/id_ecdsa", "needle harmless")
        self.write("keys/server.pem", "needle")
        self.write("web/node_modules/pkg/index.js", "needle")
        self.write(".baton/state.sqlite", "needle")
        self.write(".git/config", "needle")
        (self.repo / "blob.bin").write_bytes(b"needle\0")

        first = call_tool("search_repo_code", self.context, {"query": "needle"})

        self.assertTrue(first.ok)
        self.assertEqual(first.data["total"], 250)
        self.assertEqual(len(first.data["hits"]), 100)
        self.assertEqual(first.data["next_page"], 2)
        self.assertEqual({hit["path"] for hit in first.data["hits"]}, {"src/many.txt"})
        self.assertEqual([hit["line"] for hit in first.data["hits"]][:3], [1, 2, 3])

        second = call_tool("search_repo_code", self.context, {"query": "needle", "page": 2})
        third = call_tool("search_repo_code", self.context, {"query": "needle", "page": 3})
        beyond = call_tool("search_repo_code", self.context, {"query": "needle", "page": 4})

        self.assertEqual(len(second.data["hits"]), 100)
        self.assertEqual(second.data["next_page"], 3)
        self.assertEqual(len(third.data["hits"]), 50)
        self.assertIsNone(third.data["next_page"])
        self.assertEqual(third.data["hits"][-1]["line"], 250)
        self.assertEqual(beyond.data["hits"], [])
        self.assertIsNone(beyond.data["next_page"])

        payload = json.dumps(
            [first.data, second.data, third.data],
            ensure_ascii=False,
        )
        for blocked in (
            ".env", ".git", ".baton", "node_modules",
            "id_rsa", "id_ed25519", "id_ecdsa", "server.pem", "blob.bin",
        ):
            with self.subTest(blocked=blocked):
                self.assertNotIn(blocked, payload)

        for explicit_path in ("keys/id_ed25519", "keys/id_ecdsa"):
            with self.subTest(path=explicit_path):
                explicit = call_tool("search_repo_code", self.context, {
                    "query": "needle",
                    "path": explicit_path,
                })
                self.assertFalse(explicit.ok)
                self.assertIn("excluded", explicit.data["reason"])
                self.assertNotIn("needle", json.dumps(explicit.data, ensure_ascii=False))

    def test_search_repo_code_skips_a_file_with_a_nul_past_the_shared_sniff(self) -> None:
        (self.repo / "late-binary.bin").write_bytes(
            b"needle before\n" + b"x" * 9000 + b"\x00needle after",
        )
        self.write("plain.txt", "needle\n")

        result = call_tool("search_repo_code", self.context, {"query": "needle"})

        self.assertTrue(result.ok)
        self.assertEqual(result.data["total"], 1)
        self.assertEqual([hit["path"] for hit in result.data["hits"]], ["plain.txt"])
        payload = json.dumps(result.data)
        self.assertNotIn("late-binary.bin", payload)
        self.assertNotIn("needle before", payload)

        explicit = call_tool("search_repo_code", self.context, {
            "query": "needle",
            "path": "late-binary.bin",
        })
        self.assertTrue(explicit.ok)
        self.assertEqual(explicit.data["total"], 0)
        self.assertEqual(explicit.data["hits"], [])
        self.assertNotIn("path", explicit.data)
        explicit_payload = json.dumps(explicit.data)
        self.assertNotIn("late-binary.bin", explicit_payload)
        self.assertNotIn("needle before", explicit_payload)
        self.assertIn("binary", explicit.data["message"].lower())

    def test_search_repo_code_truncates_an_over_long_hit_line(self) -> None:
        long_line = "x" * 2500 + "needle" + "y" * 3000
        self.write("long.txt", f"{long_line}\n")

        result = call_tool("search_repo_code", self.context, {"query": "needle"})

        self.assertTrue(result.ok)
        self.assertEqual(result.data["total"], 1)
        self.assertEqual(len(result.data["hits"]), 1)
        text = result.data["hits"][0]["text"]
        self.assertNotEqual(text, long_line)
        self.assertLess(len(text.encode("utf-8")), len(long_line.encode("utf-8")))
        self.assertIn("truncated", text.lower())
        self.assertNotIn("needle", text)

    def test_search_repo_code_uses_text_file_line_numbers_with_form_feed(self) -> None:
        self.write("formfeed.txt", "alpha\x0cneedle tail\nsecond needle\n")

        result = call_tool("search_repo_code", self.context, {"query": "needle"})

        self.assertTrue(result.ok)
        self.assertEqual(result.data["total"], 2)
        self.assertEqual([hit["line"] for hit in result.data["hits"]], [1, 2])
        self.assertEqual(result.data["hits"][0]["text"], "alpha\x0cneedle tail")

    def test_search_repo_code_matches_literal_substrings_only(self) -> None:
        self.write("literal.txt", "a.b\naxb\n")

        result = call_tool("search_repo_code", self.context, {"query": "a.b"})

        self.assertTrue(result.ok)
        self.assertEqual(result.data["total"], 1)
        self.assertEqual(result.data["hits"], [{"path": "literal.txt", "line": 1, "text": "a.b"}])

    def test_unknown_arguments_are_refused(self) -> None:
        result = call_tool("list_repo_files", self.context, {"unexpected": 1})

        self.assertFalse(result.ok)
        self.assertEqual(result.data["tool"], "list_repo_files")
        self.assertIn("Unknown argument", result.data["reason"])

    def test_read_repo_file_rejects_oversized_text_file_without_reading(self) -> None:
        oversized = self.write("huge.txt", "x" * 100)
        real_read_text = Path.read_text

        def guarded_read_text(path_self: Path, *args: object, **kwargs: object) -> str:
            if path_self.resolve() == oversized.resolve():
                raise AssertionError("oversized file should not be read")
            return real_read_text(path_self, *args, **kwargs)

        with (
            patch.object(assistant_tools_repo, "_MAX_REPO_TEXT_BYTES", 64),
            patch.object(Path, "read_text", autospec=True, side_effect=guarded_read_text),
        ):
            result = call_tool("read_repo_file", self.context, {"path": "huge.txt"})

        self.assertFalse(result.ok)
        self.assertEqual(result.data["tool"], "read_repo_file")
        self.assertIn("limit", result.data["reason"].lower())
        self.assertIn("64", result.data["reason"])

    def test_search_repo_code_skips_oversized_files_and_reports_direct_target(self) -> None:
        oversized = self.write("huge.txt", "needle " + "x" * 100)
        self.write("small.txt", "needle\n")
        real_read_text = Path.read_text

        def guarded_read_text(path_self: Path, *args: object, **kwargs: object) -> str:
            if path_self.resolve() == oversized.resolve():
                raise AssertionError("oversized file should not be read")
            return real_read_text(path_self, *args, **kwargs)

        with (
            patch.object(assistant_tools_repo, "_MAX_REPO_TEXT_BYTES", 64),
            patch.object(Path, "read_text", autospec=True, side_effect=guarded_read_text),
        ):
            directory_result = call_tool("search_repo_code", self.context, {"query": "needle"})
            direct_result = call_tool("search_repo_code", self.context, {
                "query": "needle",
                "path": "huge.txt",
            })

        self.assertTrue(directory_result.ok)
        self.assertEqual(directory_result.data["total"], 1)
        self.assertEqual([hit["path"] for hit in directory_result.data["hits"]], ["small.txt"])

        self.assertTrue(direct_result.ok)
        self.assertEqual(direct_result.data["total"], 0)
        self.assertEqual(direct_result.data["hits"], [])
        self.assertIsNone(direct_result.data["next_page"])
        self.assertIn("limit", direct_result.data["message"].lower())
        self.assertIn("64", direct_result.data["message"])

    def test_search_repo_code_enforces_file_and_byte_scan_budgets_lazily(self) -> None:
        files = [self.write(f"f{i:02d}.txt", f"needle {i}\n" + ("x" * 20)) for i in range(5)]
        read_paths: list[Path] = []
        real_read_text = Path.read_text

        repo_resolved = self.repo.resolve()

        def recording_read_text(path_self: Path, *args: object, **kwargs: object) -> str:
            resolved = path_self.resolve()
            if resolved.is_relative_to(repo_resolved):
                read_paths.append(resolved)
            return real_read_text(path_self, *args, **kwargs)

        with (
            patch.object(assistant_tools_repo, "_MAX_SEARCH_FILES", 2),
            patch.object(Path, "read_text", autospec=True, side_effect=recording_read_text),
        ):
            file_limited = call_tool("search_repo_code", self.context, {"query": "needle"})

        self.assertTrue(file_limited.ok)
        self.assertTrue(file_limited.data["truncated"])
        self.assertIsNotNone(file_limited.truncated)
        self.assertEqual(file_limited.data["total"], 2)
        self.assertEqual(len(read_paths), 2)
        self.assertNotIn(files[4].resolve(), read_paths)

        read_paths.clear()
        per_file_bytes = files[0].stat().st_size
        with (
            patch.object(assistant_tools_repo, "_MAX_SEARCH_BYTES", per_file_bytes * 2),
            patch.object(Path, "read_text", autospec=True, side_effect=recording_read_text),
        ):
            byte_limited = call_tool("search_repo_code", self.context, {"query": "needle"})

        self.assertTrue(byte_limited.ok)
        self.assertTrue(byte_limited.data["truncated"])
        self.assertIsNotNone(byte_limited.truncated)
        self.assertEqual(byte_limited.data["total"], 2)
        self.assertEqual(len(read_paths), 2)


@unittest.skipUnless(shutil.which("git"), "Git is required")
class TestGitSummary(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = directory / "repo"
        self.repo.mkdir()
        global_config = directory / "gitconfig"
        global_config.write_text("", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": str(global_config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(directory),
        }))
        self.git("init", "-q", "-b", "main")
        self.context = make_context(self.repo)

    def git(self, *arguments: str) -> str:
        completed = subprocess.run(
            ["git", "-c", "user.name=VibeBaton Test", "-c", "user.email=test@example.com", *arguments],
            cwd=self.repo,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout

    def test_get_git_summary_reads_branch_status_and_last_five_commits(self) -> None:
        tracked = self.repo / "tracked.txt"
        for number in range(1, 7):
            tracked.write_text(f"version {number}\n", encoding="utf-8")
            self.git("add", "tracked.txt")
            self.git("commit", "-q", "-m", f"commit {number}")
        (self.repo / "pending.txt").write_text("pending\n", encoding="utf-8")
        os.utime(tracked, None)

        index = self.repo / ".git" / "index"
        before = index.stat().st_mtime_ns
        calls: list[list[str]] = []
        real_run = subprocess.run

        def recording_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
            command = args[0]
            if isinstance(command, list) and command and command[0] == "git":
                calls.append([str(part) for part in command])
            return real_run(*args, **kwargs)

        with patch("vibebaton.assistant_tools_repo.subprocess.run", side_effect=recording_run):
            result = call_tool("get_git_summary", self.context, {})
        after = index.stat().st_mtime_ns

        self.assertTrue(result.ok)
        self.assertTrue(result.data["available"])
        self.assertEqual(result.data["branch"], "main")
        self.assertIn("?? pending.txt", result.data["status"])
        self.assertEqual(len(result.data["commits"]), 5)
        self.assertIn("commit 6", result.data["commits"][0])
        self.assertIn("commit 2", result.data["commits"][-1])
        self.assertEqual(before, after)
        self.assertTrue(calls)
        for command in calls:
            self.assertIn("--no-optional-locks", command)

    def test_get_git_summary_reports_an_unavailable_git(self) -> None:
        with patch(
            "vibebaton.assistant_tools_repo.subprocess.run",
            side_effect=FileNotFoundError("git"),
        ):
            result = call_tool("get_git_summary", self.context, {})

        self.assertTrue(result.ok)
        self.assertFalse(result.data["available"])
        self.assertIn("Git", result.data["message"])

    def test_get_git_summary_reports_a_non_repository_workspace(self) -> None:
        plain = self.repo.parent / "plain"
        plain.mkdir()
        context = make_context(plain)

        result = call_tool("get_git_summary", context, {})

        self.assertTrue(result.ok)
        self.assertFalse(result.data["available"])
        self.assertIn("Git repository", result.data["message"])


if __name__ == "__main__":
    unittest.main()
