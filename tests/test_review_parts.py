import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests import test_repair_review as reviews
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton.config import ProviderConfig
from vibebaton.review_parts import ReviewParts, SplitError, local_lineup
from vibebaton.schemas import RunLimitPause


def _has_inherited_ace(path):
    # icacls 的本地化输出可能使用系统代码页，继承标记始终是 ASCII。
    return b"(I)" in subprocess.check_output(["icacls", str(path)])


def _read_part_markers(path: Path) -> tuple[str, str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return lines[0], "\n".join(lines[1:-1]), lines[-1]


class ReviewPartsTests(unittest.TestCase):
    def test_complete_unicode_packet_and_read_receipt(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        files = {"F1": "中文🙂\r\n" * 300000, "F2": "验" * 190000,
                 "H1": "diff --git a/a b/a\n+中文\ndiff --git a/b b/b\n+🙂"}
        text = json.dumps(dict(criteria=["原文"], artifacts=files, approvals=["已批准"]),
                          ensure_ascii=False, separators=(",", ":"))
        self.assertGreater(len(text), 2_290_000)
        packet = ReviewParts.create(root, text, files)
        manifest_text = packet.manifest.read_text(encoding="utf-8")
        index = json.loads(manifest_text)
        chunks = [packet.manifest.parent / p["name"] for p in index["parts"]]
        self.assertGreaterEqual(sum(p["source"] == "H1" for p in index["parts"]), 2)
        # Random markers must live ONLY in part files, never in manifest or prompt.
        prompt_text = packet.prompt(4000)
        for tok in packet.expected_receipt:
            self.assertNotIn(tok, manifest_text)
            self.assertNotIn(tok, prompt_text)
        # Reconstruct byte-for-byte original JSON by stripping head/tail and inserted newlines.
        restored_chunks = []
        receipt = []
        for path, part in zip(chunks, index["parts"]):
            head, body, tail = _read_part_markers(path)
            receipt.extend([head, tail])
            raw_body = body.replace("\n", "") if part["wrapped"] else body
            restored_chunks.append(raw_body.encode("utf-8"))
        data = b"".join(restored_chunks)
        self.assertEqual(data, text.encode("utf-8"))
        self.assertEqual(index["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual((packet.manifest.parent / "full.json").read_bytes(), data)
        # Valid read_receipt passes; missing, out-of-order, or partial receipt rejected.
        packet.verify()
        packet.verify(json.dumps({"verdict": "PASS", "read_receipt": receipt}))
        packet.verify("```json\n" + json.dumps({"verdict": "PASS", "read_receipt": receipt}) + "\n```")
        with self.assertRaises(SplitError):
            packet.verify(json.dumps({"verdict": "PASS"}))
        with self.assertRaises(SplitError):
            packet.verify(json.dumps({"verdict": "PASS", "read_receipt": list(reversed(receipt))}))
        with self.assertRaises(SplitError):
            packet.verify(json.dumps({"verdict": "PASS", "read_receipt": receipt[:-1]}))
        with self.assertRaises(SplitError):
            packet.verify('{"a":' + "[" * 12000 + "]" * 12000 + "}")
        for path in (chunks[1], packet.manifest.parent / "full.json", packet.manifest):
            original = path.read_bytes()
            path.write_bytes(b"!" + original[1:])
            with self.assertRaises(SplitError):
                packet.verify()
            path.unlink()
            with self.assertRaises(SplitError):
                packet.verify()
            path.write_bytes(original)
        index["parts"][0]["name"] = "../outside"
        packet.manifest.write_text(json.dumps(index))
        with self.assertRaises(SplitError):
            packet.verify()

    def test_create_raises_split_error_on_truncated_artifacts(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with self.assertRaises(SplitError):
            ReviewParts.create(root, '{"a":1,"artifacts":{"k":"x"}}', {"k": "x" * 10})

    def test_icacls_localized_output(self):
        from unittest.mock import patch

        run = subprocess.check_output
        for marker in ("(I)(F)", "(F)"):
            data = f"用户:{marker}".encode("gbk")
            cmd = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({data!r})"]
            with patch.object(subprocess, "check_output", lambda args, **kw: run(cmd, **kw)):
                self.assertEqual(_has_inherited_ace(Path(".")), marker == "(I)(F)")

    @unittest.skipUnless(os.name == "nt", "Windows NTFS ACL check")
    def test_windows_review_dir_inherits_parent_acl(self):
        test_root = Path(tempfile.gettempdir()) / f"vb-acl-test-{secrets.token_hex(6)}"
        test_root.mkdir(exist_ok=False)
        self.addCleanup(shutil.rmtree, test_root, True)

        self.assertTrue(_has_inherited_ace(test_root))

        files = {"F1": "content"}
        text = json.dumps(dict(criteria=["ok"], artifacts=files, approvals=[]),
                          ensure_ascii=False, separators=(",", ":"))
        packet = ReviewParts.create(test_root, text, files)
        self.assertTrue(packet.manifest.parent.name.startswith("review-"))
        self.assertEqual(packet.manifest.parent.parent, test_root.resolve())
        packet.verify()

        self.assertTrue(_has_inherited_ace(packet.manifest.parent))

    def test_transport_is_checked_for_every_seat(self):
        providers = {p.name: p for p in (
            ProviderConfig("remote", type="http", command=["codex", "exec"]),
            ProviderConfig("codex", command=["other"]),
            ProviderConfig("local", command=["codex.exe", "exec", "--model", "{model}", "-"]),
            ProviderConfig("claude_ok", command=["claude.exe", "-p", "--model", "{model}", "--output-format", "json"]),
            ProviderConfig("claude_no_print", command=["claude", "--model", "{model}"]),
            ProviderConfig("claude_arg", command=["claude", "--print", "--model", "{model}"], prompt_via="arg"),
            ProviderConfig("claude_http", type="http", command=["claude", "-p"]),
            ProviderConfig("agy_ok", command=["agy", "--model", "{model_name}", "-p", "{prompt}"], prompt_via="arg"),
            ProviderConfig("agy_http", type="http", command=["agy", "-p", "{prompt}"]),
        )}
        seats = tuple(key + ":model" for key in providers)
        self.assertEqual(local_lineup(providers, seats), ("local:model", "claude_ok:model", "agy_ok:model"))
        self.assertEqual(local_lineup(providers, ("claude_ok:model",)), ("claude_ok:model",))
        self.assertEqual(local_lineup(providers, ("agy_ok:model",)), ("agy_ok:model",))
        with self.assertRaises(SplitError):
            local_lineup(providers, ("remote:model", "codex:model", "claude_no_print:model", "claude_arg:model", "claude_http:model", "agy_http:model"))


class SplitDispatchTests(EngineHarness):
    def setUp(self):
        super().setUp()
        reviews.ReviewIntegrationTests.prepare(self)
        self.sample = replace(self.sample, max_chars=16000, approvals=("保留原文" * 10000,))
        self.engine.cfg.providers["main"].command = ["codex", "exec", "--model", "{model}", "-"]

    def review(self, *args, **kwargs):
        root = self.engine._runtime_dir("v1")
        manifest = sorted(root.glob("review-*/manifest.json"), key=lambda p: p.stat().st_mtime)[-1]
        data = json.loads(manifest.read_bytes())
        paths = [manifest.parent / p["name"] for p in data["parts"]]
        receipt = []
        raw_chunks = []
        for p, part in zip(paths, data["parts"]):
            head, body, tail = _read_part_markers(p)
            receipt.extend([head, tail])
            raw_chunks.append((body.replace("\n", "") if part["wrapped"] else body).encode("utf-8"))
        raw = b"".join(raw_chunks)
        self.assertEqual(json.loads(raw)["approvals"], list(self.sample.approvals))
        if self.tamper:
            paths[-1].write_bytes(b"changed")
        payload = dict(reviews.initial_pass(), summary="已核对全部分片", read_receipt=receipt)
        return reviews.ReviewIntegrationTests.reply(self, payload)

    async def test_local_pass_and_redacts_persisted_tokens(self):
        self.sample = replace(self.sample, approvals=("完整" * 1_145_000,))
        self.tamper = False
        self.cli.side_effect = self.review
        self.assertEqual((await reviews.ReviewIntegrationTests.call(self)).verdict, "PASS")
        self.assertEqual(self.cli.await_count, 1)
        # Random read_receipt markers must never persist in out/ or live/ artifacts.
        rt = self.engine._runtime_dir("v1")
        manifest, = rt.glob("review-*/manifest.json")
        data = json.loads(manifest.read_bytes())
        tokens = [tok for p in data["parts"] for tok in (_read_part_markers(manifest.parent / p["name"])[0],
                                                         _read_part_markers(manifest.parent / p["name"])[2])]
        for folder in (rt / "out", rt / "live"):
            if folder.is_dir():
                for artifact in folder.iterdir():
                    text = artifact.read_text(encoding="utf-8", errors="replace")
                    for tok in tokens:
                        self.assertNotIn(tok, text)

    async def test_malformed_first_reply_keeps_correction_round(self):
        self.tamper = False
        calls = 0

        def responder(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return reviews.ReviewIntegrationTests.reply(self, "not-json-at-all")
            return self.review(*args, **kwargs)

        self.cli.side_effect = responder
        self.assertEqual((await reviews.ReviewIntegrationTests.call(self)).verdict, "PASS")
        self.assertEqual(calls, 2)

    async def test_changed_before_acceptance(self):
        self.tamper = True
        self.cli.side_effect = self.review
        with self.assertRaises(RunLimitPause):
            await reviews.ReviewIntegrationTests.call(self)
        self.assertEqual(self.cli.await_count, 1)
        self.assertFalse(self.store.get_repair_state(self.node).reviews)

    async def test_remote_never_receives_index(self):
        self.engine.cfg.providers["main"].type = "http"
        with self.assertRaises(RunLimitPause):
            await reviews.ReviewIntegrationTests.call(self)
        self.cli.assert_not_awaited()
        self.assertFalse(reviews.ReviewIntegrationTests.events(self, "role_invoked"))
