from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import web_auth
from vibebaton._atomic_fs import atomic_replace, atomic_unlink, suppress_unlink


def _win_perm_error(winerror: int | None) -> PermissionError:
    exc = PermissionError("access denied")
    if winerror is not None:
        exc.winerror = winerror  # type: ignore[attr-defined]
    return exc


class AtomicFsTests(unittest.TestCase):
    def test_atomic_replace_retries_winerror_32_and_5_then_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src.tmp"
            dst = Path(tmp) / "dst.json"
            src.write_text("new", encoding="utf-8")
            dst.write_text("old", encoding="utf-8")

            real_replace = os.replace
            failures = [_win_perm_error(32), _win_perm_error(5)]
            attempts = 0

            def flaky_replace(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> None:
                nonlocal attempts
                attempts += 1
                if failures:
                    raise failures.pop(0)
                real_replace(a, b)

            with patch("os.replace", side_effect=flaky_replace), patch("vibebaton._atomic_fs.time.sleep"):
                atomic_replace(src, dst)

            self.assertEqual(attempts, 3)
            self.assertEqual(dst.read_text(encoding="utf-8"), "new")
            self.assertFalse(src.exists())

    def test_atomic_replace_does_not_retry_non_sharing_permission_error(self) -> None:
        for winerror in (None, 13):
            with self.subTest(winerror=winerror):
                attempts = 0

                def fail_replace(_src: str | os.PathLike[str], _dst: str | os.PathLike[str]) -> None:
                    nonlocal attempts
                    attempts += 1
                    raise _win_perm_error(winerror)

                with patch("os.replace", side_effect=fail_replace), patch(
                    "vibebaton._atomic_fs.time.sleep"
                ) as sleep_mock:
                    with self.assertRaises(PermissionError):
                        atomic_replace("a", "b")

                self.assertEqual(attempts, 1)
                sleep_mock.assert_not_called()

    def test_atomic_unlink_retries_winerror_32_and_supports_missing_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ephemeral.json"
            target.write_text("data", encoding="utf-8")

            real_unlink = Path.unlink
            attempts = 0

            def flaky_unlink(self_path: Path, missing_ok: bool = False) -> None:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise _win_perm_error(32)
                real_unlink(self_path, missing_ok=missing_ok)

            with patch.object(Path, "unlink", autospec=True, side_effect=flaky_unlink), patch(
                "vibebaton._atomic_fs.time.sleep"
            ):
                atomic_unlink(target)

            self.assertEqual(attempts, 2)
            self.assertFalse(target.exists())

            # missing_ok=True succeeds on an already-deleted file.
            atomic_unlink(target, missing_ok=True)
            with self.assertRaises(FileNotFoundError):
                atomic_unlink(target, missing_ok=False)

    def test_suppress_unlink_swallows_permission_error_without_masking_outer_exception(self) -> None:
        suppress_unlink(None)
        with patch.object(Path, "unlink", side_effect=_win_perm_error(32)):
            with self.assertRaisesRegex(RuntimeError, "outer failure"):
                try:
                    raise RuntimeError("outer failure")
                finally:
                    suppress_unlink(Path("locked.tmp"))

    def test_consume_locked_desktop_code_recovers_from_transient_winerror_32(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            creds = Path(tmp) / "credentials.json"
            code = web_auth.issue_desktop_code(creds)
            code_path = web_auth.resolve_desktop_code_path(creds)

            real_unlink = Path.unlink
            attempts = 0

            def flaky_unlink(self_path: Path, missing_ok: bool = False) -> None:
                nonlocal attempts
                if self_path == code_path:
                    attempts += 1
                    if attempts == 1:
                        raise _win_perm_error(32)
                real_unlink(self_path, missing_ok=missing_ok)

            with patch.object(Path, "unlink", autospec=True, side_effect=flaky_unlink), patch(
                "vibebaton._atomic_fs.time.sleep"
            ):
                consumed = web_auth._consume_locked_desktop_code(code_path, code, time.time())

            self.assertTrue(consumed)
            self.assertEqual(attempts, 2)
            self.assertFalse(code_path.exists())


if __name__ == "__main__":
    unittest.main()
