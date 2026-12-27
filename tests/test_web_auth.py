"""Tests for pure-stdlib QR SVG generation, remote pairing auth, and HTTP security gates."""

from __future__ import annotations

import io
import json
import os
import re
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from tests import repair_fixtures as fx
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton import credentials, guided_session, opencode_api, qr_svg, web_auth, web_server
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


class QrSvgTests(unittest.TestCase):
    """Verify ISO/IEC 18004 Byte-mode QR SVG encoder invariants."""

    def test_encodes_versions_1_to_10_with_finder_timing_and_dark_module(self) -> None:
        samples = [
            ("v1", "http://100.64.0.1:7860/?pair=ABCD-EFGH-JKLM", 21),
            ("v4", "https://studio.example.ts.net/?pair=WXYZ-2345-6789&device=pixel-9-pro-max-remote", 29),
            ("v7", "https://remote.example.com/" + ("a" * 115), 45),
            ("v10", "https://remote.example.com/" + ("b" * 230), 57),
        ]
        for label, text, expected_min_size in samples:
            with self.subTest(label=label):
                grid = qr_svg.encode_qr_matrix(text)
                size = len(grid)
                self.assertGreaterEqual(size, expected_min_size)
                self.assertEqual((size - 17) % 4, 0)
                for row in grid:
                    self.assertEqual(len(row), size)
                # Top-left 7x7 finder outer ring
                for i in range(7):
                    self.assertTrue(grid[0][i])
                    self.assertTrue(grid[6][i])
                    self.assertTrue(grid[i][0])
                    self.assertTrue(grid[i][6])
                # Timing pattern alternating modules along row 6 / col 6 between finders
                for i in range(8, size - 8):
                    self.assertEqual(grid[6][i], i % 2 == 0)
                    self.assertEqual(grid[i][6], i % 2 == 0)
                # Dark module at (8, size - 8)
                self.assertTrue(grid[size - 8][8])

                svg = qr_svg.encode_qr_svg(text)
                self.assertTrue(svg.startswith("<svg xmlns=\"http://www.w3.org/2000/svg\""))
                self.assertIn(f'viewBox="0 0 {size + 8} {size + 8}"', svg)
                self.assertTrue(svg.endswith("</svg>"))

    def test_rejects_oversized_payload_or_negative_border(self) -> None:
        with self.assertRaises(ValueError):
            qr_svg.encode_qr_matrix("x" * 280)
        with self.assertRaises(ValueError):
            qr_svg.encode_qr_svg("hi", border=-1)

    def test_format_bits_and_payload_roundtrip_iso18004(self) -> None:
        samples = [
            "http://192.168.1.10:7860/?pair=ABCD-EFGH-JKLM",
            "https://studio.example.ts.net/?pair=WXYZ-2345-6789&device=pixel-9-pro-max-remote",
            "https://remote.example.com/" + ("a" * 115),
        ]
        mask_fns = [
            lambda x, y: (x + y) % 2 == 0,
            lambda x, y: y % 2 == 0,
            lambda x, y: x % 3 == 0,
            lambda x, y: (x + y) % 3 == 0,
            lambda x, y: (x // 3 + y // 2) % 2 == 0,
            lambda x, y: (x * y) % 2 + (x * y) % 3 == 0,
            lambda x, y: ((x * y) % 2 + (x * y) % 3) % 2 == 0,
            lambda x, y: ((x + y) % 2 + (x * y) % 3) % 2 == 0,
        ]
        for text in samples:
            with self.subTest(text=text[:40]):
                grid = qr_svg.encode_qr_matrix(text)
                size = len(grid)
                version = (size - 17) // 4
                spec = next(s for s in qr_svg._VERSION_SPECS if s[0] == version)
                _, total_data, _, block_groups, align_centers = spec

                # Read both format-information copies using ISO/IEC 18004 coordinates.
                copy1 = 0
                for i in range(6):
                    copy1 |= int(grid[i][8]) << i
                copy1 |= int(grid[7][8]) << 6
                copy1 |= int(grid[8][8]) << 7
                copy1 |= int(grid[8][7]) << 8
                for i in range(9, 15):
                    copy1 |= int(grid[8][14 - i]) << i

                copy2 = 0
                for i in range(8):
                    copy2 |= int(grid[8][size - 1 - i]) << i
                for i in range(8, 15):
                    copy2 |= int(grid[size - 15 + i][8]) << i

                self.assertEqual(copy1, copy2)
                unmasked_fmt = copy1 ^ 0x5412
                # Verify BCH(15, 5) syndrome remainder == 0.
                rem = unmasked_fmt
                for shift in range(14, 9, -1):
                    if (rem >> shift) & 1:
                        rem ^= 0x537 << (shift - 10)
                self.assertEqual(rem & 0x3FF, 0)
                ec_level = (unmasked_fmt >> 13) & 0b11
                mask = (unmasked_fmt >> 10) & 0b111
                self.assertEqual(ec_level, 0b01)  # ECC Level L

                # Recompute function-module mask and read data bits in zigzag order.
                _, is_func = qr_svg._draw_function_patterns(size, version, align_centers)
                bits: list[int] = []
                upward = True
                right = size - 1
                while right >= 1:
                    if right == 6:
                        right = 5
                    rows = range(size - 1, -1, -1) if upward else range(size)
                    for y in rows:
                        for j in range(2):
                            x = right - j
                            if not is_func[y][x]:
                                bit = grid[y][x] ^ mask_fns[mask](x, y)
                                bits.append(int(bit))
                    upward = not upward
                    right -= 2

                all_cw = bytes(
                    sum(bits[idx + b] << (7 - b) for b in range(8))
                    for idx in range(0, (len(bits) // 8) * 8, 8)
                )
                # De-interleave data codewords across blocks.
                block_lens = [blk_len for count, blk_len in block_groups for _ in range(count)]
                blocks: list[list[int]] = [[] for _ in block_lens]
                pos = 0
                for col in range(max(block_lens)):
                    for b_idx, blk_len in enumerate(block_lens):
                        if col < blk_len:
                            blocks[b_idx].append(all_cw[pos])
                            pos += 1
                data_bytes = bytes(byte for blk in blocks for byte in blk)[:total_data]

                data_bits = "".join(f"{b:08b}" for b in data_bytes)
                self.assertEqual(data_bits[:4], "0100")  # Byte mode
                len_bits = 8 if version <= 9 else 16
                payload_len = int(data_bits[4 : 4 + len_bits], 2)
                start = 4 + len_bits
                decoded = bytes(
                    int(data_bits[start + i * 8 : start + (i + 1) * 8], 2)
                    for i in range(payload_len)
                ).decode("utf-8")
                self.assertEqual(decoded, text)


class RemoteAuthManagerTests(unittest.TestCase):
    """Verify one-time pairing, SHA-256 cookie hashing, backoff, and revocation."""

    def test_pairing_exchange_stores_only_token_digest_and_enforces_backoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            now = [1_800_000_000.0]
            auth_path = Path(tmp) / "remote_auth.json"
            mgr = web_auth.RemoteAuthManager(auth_path, clock=lambda: now[0])
            mgr.update_config(enabled=True)

            pairing = mgr.create_pairing_code("https://baton.ts.net:7860/")
            code = pairing["pairing_code"]
            self.assertRegex(code, r"^[2-9A-Z]{4}-[2-9A-Z]{4}-[2-9A-Z]{4}$")
            self.assertEqual(pairing["pair_url"], f"https://baton.ts.net:7860/?pair={code}")
            self.assertIn("<svg", pairing["qr_svg"])

            # Bad codes from an IP trigger exponential lockout after 3 failures.
            for attempt in range(2):
                with self.subTest(attempt=attempt), self.assertRaises(web_auth.InvalidPairingCodeError):
                    mgr.exchange_pairing_code("WRONG-CODE-0000", client_ip="192.0.2.50")
            with self.assertRaises(web_auth.AuthRateLimitedError) as rl:
                mgr.exchange_pairing_code("WRONG-CODE-0000", client_ip="192.0.2.50")
            self.assertEqual(rl.exception.retry_after_sec, 1)
            self.assertTrue(rl.exception.code_rejected)
            # Until the wait is over, codes are turned away without being looked at.
            with self.assertRaises(web_auth.AuthRateLimitedError) as waiting:
                mgr.exchange_pairing_code(code, client_ip="192.0.2.50")
            self.assertFalse(waiting.exception.code_rejected)

            # Different IP can pair cleanly; pairing code is single-use.
            raw_token, meta = mgr.exchange_pairing_code(
                code.lower().replace("-", " "),
                client_ip="100.64.1.9",
                device_label="Pixel Phone",
            )
            self.assertTrue(raw_token)
            self.assertEqual(meta["label"], "Pixel Phone")
            self.assertIsNotNone(mgr.verify_session_token(raw_token))

            persisted = auth_path.read_text(encoding="utf-8")
            self.assertNotIn(raw_token, persisted)
            self.assertNotIn(code.replace("-", ""), persisted)

            with self.assertRaises(web_auth.InvalidPairingCodeError):
                mgr.exchange_pairing_code(code, client_ip="100.64.1.9")

            # Revoking invalidates token immediately.
            removed = mgr.revoke_sessions()
            self.assertEqual(removed, 1)
            self.assertIsNone(mgr.verify_session_token(raw_token))

    def test_consume_locked_desktop_code_deeply_nested_json_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code_path = Path(tmp) / "desktop_login.json"
            code_path.write_text("[" * 12000 + "]" * 12000, encoding="utf-8")
            self.assertIs(web_auth._consume_locked_desktop_code(code_path, "secret-code", 100.0), False)
            self.assertFalse(code_path.exists())

    def test_pairing_create_and_exchange_rejected_when_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            auth_path = Path(tmp) / "remote_auth.json"
            mgr = web_auth.RemoteAuthManager(auth_path, clock=lambda: 1_800_000_000.0)

            with self.assertRaises(web_auth.RemoteAuthDisabledError):
                mgr.create_pairing_code("https://baton.ts.net:7860/")
            self.assertIsNone(mgr._pending_pairing)

            mgr.update_config(enabled=True)
            code = mgr.create_pairing_code("https://baton.ts.net:7860/")["pairing_code"]
            mgr._enabled = False
            with self.assertRaises(web_auth.InvalidPairingCodeError):
                mgr.exchange_pairing_code(code, client_ip="100.64.1.9")
            self.assertEqual(mgr.get_config_snapshot()["sessions"], [])


class WebServerRemoteAuthTests(GuidedApiTestCase):
    """End-to-end HTTP and SSE enforcement for remote auth and desktop privilege boundaries."""

    def _raw_http(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], dict | str]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req_headers = dict(headers or {})
        if body is not None:
            req_headers.setdefault("Content-Type", "application/json")
        req = Request(self.base + path, data=data, headers=req_headers, method=method)
        try:
            with urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8")
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                try:
                    return resp.status, hdrs, json.loads(raw)
                except ValueError:
                    return resp.status, hdrs, raw
        except HTTPError as exc:
            raw = exc.read().decode("utf-8")
            hdrs = {k.lower(): v for k, v in exc.headers.items()}
            try:
                return exc.code, hdrs, json.loads(raw)
            except ValueError:
                return exc.code, hdrs, raw

    def _seed_ready_lineage_run(self) -> str:
        run_id = "run-remote-gate-01"
        head = _git(self.repo, "rev-parse", "HEAD")
        base_ref = _git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")
        self.server.store.create_run(self.repo, self.repo / ".baton" / "00_RFC.md", run_id=run_id)
        fx.legacy_sample(self.server.store, run_id)
        plan = PlanDAG(
            rfc_version="v1",
            complexity_tier="small",
            summary="Remote mobile signoff",
            milestones=[MilestoneSpec(id="M1", title="M1", tasks=[TaskSpec(id="T1", title="T1")])],
        )
        self.server.store.register_plan(run_id, plan)
        self.server.store.update_run_status(run_id, RunStatus.READY_FOR_FINAL_GATE, summary="Ready")
        run_row = self.server.store.get_run(run_id)
        assert run_row is not None
        dev_branch = str(run_row.get("dev_branch") or f"baton/runs/{run_id}")
        _git(self.repo, "branch", "-f", dev_branch, head)
        with self.server.store._connect() as conn:
            conn.execute(
                "UPDATE runs SET base_ref = ?, start_sha = ?, result_sha = ? WHERE id = ?",
                (base_ref, head, head, run_id),
            )
        return run_id

    def test_non_loopback_bind_allowed_when_remote_auth_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cred_path = Path(tmp) / "credentials.json"
            mgr = web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(cred_path))
            mgr.update_config(enabled=True)
            with patch.dict(os.environ), patch("sys.stderr", new=io.StringIO()) as err:
                os.environ.pop("VIBEBATON_ALLOW_REMOTE", None)
                srv = web_server.VibeBatonWebServer(
                    self.repo, host="0.0.0.0", port=0, credentials_path=cred_path
                )
            self.addCleanup(srv.server.server_close)
            self.assertIn("authentication is active", err.getvalue())

    def test_tunnel_and_tailscale_auth_flow_revocation_and_finalize_boundary(self) -> None:
        run_id = self._seed_ready_lineage_run()

        # Enabling remote access issues a desktop session; desktop requests then carry its cookie.
        status, headers, cfg = self._raw_http(
            "PUT",
            "/api/remote-auth/config",
            body={"enabled": True, "allow_plaintext_lan": False, "allow_remote_finalize": False},
        )
        self.assertEqual(status, 200, cfg)
        self.assertTrue(cfg["enabled"])
        cookie = headers["set-cookie"]
        self.assertIn(f"{web_auth.COOKIE_NAME}=", cookie)
        desktop = {"Cookie": cookie.split(";", 1)[0]}

        # DNS-rebinding Host: evil.example is not a desktop session and must authenticate.
        st_reb, _, body_reb = self._raw_http("GET", "/api/health", headers={"Host": "evil.example"})
        self.assertEqual(st_reb, 401, body_reb)
        self.assertEqual(body_reb["status"], "auth_required")
        self.assertNotIn("trusted_local", body_reb)

        # Proxy headers from loopback simulate Cloudflare Tunnel HTTPS remote access.
        tunnel_headers = {
            "X-Forwarded-For": "203.0.113.10",
            "X-Forwarded-Proto": "https",
            "Host": "studio.example.com",
        }
        st_unauth, _, body_unauth = self._raw_http("GET", "/api/runs", headers=tunnel_headers)
        self.assertEqual(st_unauth, 401, body_unauth)
        self.assertEqual(body_unauth["code"], "AUTH_REQUIRED")

        # Plaintext LAN IP via loopback XFF is blocked until allow_plaintext_lan=True.
        lan_headers = {"X-Forwarded-For": "192.168.1.44", "Host": "192.168.1.10:7860"}
        st_lan, _, body_lan = self._raw_http("GET", "/api/runs", headers=lan_headers)
        self.assertEqual(st_lan, 403, body_lan)
        self.assertEqual(body_lan["code"], "PLAINTEXT_LAN_DISABLED")

        # Tailscale IP (100.64.x.x) is permitted without allow_plaintext_lan, still requires pairing auth.
        ts_headers = {"X-Forwarded-For": "100.88.12.34", "Host": "100.88.12.2:7860"}
        st_ts_noauth, _, _ = self._raw_http("GET", "/api/runs", headers=ts_headers)
        self.assertEqual(st_ts_noauth, 401)

        # Pair on desktop, log in over HTTPS tunnel, receive HttpOnly SameSite=Strict Secure cookie.
        st_pair, _, pair = self._raw_http(
            "POST",
            "/api/remote-auth/pair",
            body={"base_url": "https://studio.example.com"},
            headers=desktop,
        )
        self.assertEqual(st_pair, 200, pair)
        st_login, hdrs_login, body_login = self._raw_http(
            "POST",
            "/api/remote-auth/login",
            body={"code": pair["pairing_code"], "device_label": "iPhone Safari"},
            headers={**tunnel_headers, "Origin": "https://studio.example.com"},
        )
        self.assertEqual(st_login, 200, body_login)
        cookie_hdr = hdrs_login.get("set-cookie", "")
        self.assertIn("vb_remote_session=", cookie_hdr)
        self.assertIn("HttpOnly", cookie_hdr)
        self.assertIn("SameSite=Strict", cookie_hdr)
        self.assertIn("Secure", cookie_hdr)
        cookie_kv = cookie_hdr.split(";", 1)[0]
        authed_tunnel = {**tunnel_headers, "Origin": "https://studio.example.com", "Cookie": cookie_kv}

        # Authenticated remote health reports is_remote=True & allow_remote_finalize=False.
        st_health, _, body_health = self._raw_http("GET", "/api/health", headers=authed_tunnel)
        self.assertEqual(st_health, 200, body_health)
        self.assertIs(body_health["trusted_local"], False)
        self.assertTrue(body_health["remote_auth"]["is_remote"])
        self.assertFalse(body_health["remote_auth"]["allow_remote_finalize"])

        # Remote can read runs & SSE stream.
        st_runs, _, _ = self._raw_http("GET", "/api/runs", headers=authed_tunnel)
        self.assertEqual(st_runs, 200)
        st_sse, _, _ = self._raw_http("GET", "/api/runs/stream?once=1", headers=authed_tunnel)
        self.assertEqual(st_sse, 200)

        # Desktop-only settings & credentials endpoints remain blocked for remote session.
        st_adm, _, body_adm = self._raw_http("GET", "/api/remote-auth/config", headers=authed_tunnel)
        self.assertEqual(st_adm, 403)
        self.assertEqual(body_adm["code"], "LOCAL_DESKTOP_ONLY")

        store = self.server.store
        store.update_run_status(run_id, RunStatus.PAUSED)
        store.log_event(run_id, "daemon_spawn_failed")
        workspace = {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}
        url = f"/api/runs/{run_id}/recovery"
        query = urlencode({"expected_workspace": json.dumps(workspace)})
        before = store.get_events_after(0)
        with patch.object(self.server, "daemon_spawner") as spawn:
            status, _, plan = self._raw_http("GET", f"{url}?{query}", headers=authed_tunnel)
            self.assertEqual(status, 200, plan)
            self.assertEqual(plan["action"], "resume", plan)
            self.assertTrue(plan["can_execute"])
            self.assertEqual(store.get_events_after(0), before)
            status, _, denied = self._raw_http(
                "POST", url, headers=authed_tunnel, body={"expected_workspace": workspace, "plan_id": plan["plan_id"]},
            )
            self.assertEqual(status, 403, denied)
            self.assertEqual(denied["code"], "LOCAL_DESKTOP_ONLY")
            self.assertEqual(store.get_events_after(0), before)
            spawn.assert_not_called()
        store.update_run_status(run_id, RunStatus.READY_FOR_FINAL_GATE, summary="Ready")

        # Remote can read live-output, diff, and evidence even when allow_remote_finalize=False.
        st_live, _, _ = self._raw_http("GET", f"/api/runs/{run_id}/live-output?target=T1", headers=authed_tunnel)
        self.assertEqual(st_live, 200)
        st_diff, _, _ = self._raw_http("GET", f"/api/runs/{run_id}/diff", headers=authed_tunnel)
        self.assertEqual(st_diff, 200)
        st_evid, _, _ = self._raw_http("GET", f"/api/runs/{run_id}/evidence", headers=authed_tunnel)
        self.assertEqual(st_evid, 200)

        # Remote final approve & rollback are blocked while allow_remote_finalize=False.
        st_fin, _, body_fin = self._raw_http(
            "POST",
            f"/api/runs/{run_id}/finalize",
            body={"action": "approve", "note": "ship from phone"},
            headers=authed_tunnel,
        )
        self.assertEqual(st_fin, 403, body_fin)
        self.assertEqual(body_fin["code"], "REMOTE_FINALIZE_DISABLED")
        st_fin_rb, _, body_fin_rb = self._raw_http(
            "POST",
            f"/api/runs/{run_id}/finalize",
            body={"action": "rollback", "note": "rollback from phone"},
            headers=authed_tunnel,
        )
        self.assertEqual(st_fin_rb, 403, body_fin_rb)
        self.assertEqual(body_fin_rb["code"], "REMOTE_FINALIZE_DISABLED")
        st_rb, _, body_rb = self._raw_http(
            "POST",
            f"/api/runs/{run_id}/rollback",
            body={"mode": "undo"},
            headers=authed_tunnel,
        )
        self.assertEqual(st_rb, 403, body_rb)
        self.assertEqual(body_rb["code"], "REMOTE_FINALIZE_DISABLED")

        # Desktop enables allow_remote_finalize -> remote finalize call reaches handler (not 403 REMOTE_FINALIZE_DISABLED).
        st_upd, _, _ = self._raw_http(
            "PUT", "/api/remote-auth/config", body={"allow_remote_finalize": True}, headers=desktop
        )
        self.assertEqual(st_upd, 200)
        st_fin2, _, body_fin2 = self._raw_http(
            "POST",
            f"/api/runs/{run_id}/finalize",
            body={"action": "approve", "note": "approved", "background": False},
            headers=authed_tunnel,
        )
        self.assertNotEqual(body_fin2.get("code") if isinstance(body_fin2, dict) else None, "REMOTE_FINALIZE_DISABLED")
        self.assertIn(st_fin2, (200, 202), body_fin2)

        # Revoking all devices on desktop immediately invalidates existing mobile cookie.
        st_rev, _, body_rev = self._raw_http("POST", "/api/remote-auth/revoke", body={}, headers=desktop)
        self.assertEqual(st_rev, 200, body_rev)
        self.assertGreaterEqual(body_rev["revoked"], 1)
        st_after, _, _ = self._raw_http("GET", "/api/runs", headers=authed_tunnel)
        self.assertEqual(st_after, 401)
        st_sse_after, _, _ = self._raw_http("GET", "/api/runs/stream?once=1", headers=authed_tunnel)
        self.assertEqual(st_sse_after, 401)

    def test_paired_device_starts_work_only_when_the_desktop_allows_it(self) -> None:
        """需求里的检查命令会在这台电脑上运行，所以配对的设备默认不能发车，也不能换掉蓝图。"""
        run_id = self._seed_ready_lineage_run()
        config = "/api/remote-auth/config"
        _, headers, shown = self._raw_http("PUT", config, body={"enabled": True})
        self.assertIs(shown["allow_remote_launch"], False)
        desktop = {"Cookie": headers["set-cookie"].split(";", 1)[0]}
        tunnel = {"X-Forwarded-For": "203.0.113.10", "X-Forwarded-Proto": "https", "Host": "studio.example.com"}
        _, _, pair = self._raw_http("POST", "/api/remote-auth/pair", body={"base_url": "https://studio.example.com"},
                                    headers=desktop)
        _, headers, _ = self._raw_http("POST", "/api/remote-auth/login", body={"code": pair["pairing_code"]}, headers=tunnel)
        phone = {**tunnel, "Cookie": headers["set-cookie"].split(";", 1)[0]}
        revised = "Shorter.\n\nRevised blueprint:\n\n# Greeting\n"
        team = {"roles": {name: role.provider for name, role in self.server.loader.current.roles.items()}, "model_overrides": {}}
        attempts = (("/api/runs/start", {}), ("/api/runs", {}),
                    (f"/api/runs/{run_id}/request-changes", {"note": "Shorter.", "lineup": team}),
                    (f"/api/runs/{run_id}/request-changes", {"note": revised.replace("\n", "\r\n")}),
                    (f"/api/runs/{run_id}/request-changes", {"note": revised.replace("\n", "\r")}),
                    (f"/api/runs/{run_id}/request-changes", {"note": revised}),
                    (f"/api/runs/{run_id}/finalize", {"action": "revise", "note": revised}),
                    ("/api/brainstorm/confirm", {"rfc_markdown": revised}),
                    (f"/api/runs/{run_id}/stop-and-replan", {}))
        self.assertEqual(self._raw_http("PUT", "/api/guided/session", headers=phone, body={
            "session": {"replan_pending": {run_id: "{}", "other": "{}"}}})[0], 200)
        for allowed in (False, True):
            _, _, shown = self._raw_http("PUT", config, body={"allow_remote_launch": allowed}, headers=desktop)
            self.assertIs(shown["allow_remote_launch"], allowed)
            _, _, health = self._raw_http("GET", "/api/health", headers=phone)
            self.assertIs(health["remote_auth"]["allow_remote_launch"], allowed)
            for path, body in attempts:
                with self.subTest(allowed=allowed, path=path):
                    status, _, reply = self._raw_http("POST", path, body=body, headers=phone)
                    self.assertEqual((status, reply.get("code")) == (403, "REMOTE_LAUNCH_DISABLED"), not allowed, reply)
            if not allowed:  # refused before anything changed
                self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
                self.assertFalse((self.repo / ".baton" / "00_RFC.md").exists())
                self.assertEqual(guided_session.load_session(self.repo)["replan_pending"], {"other": "{}"})
        self.assertEqual(self._raw_http("PUT", config, body={"allow_remote_launch": "false"}, headers=desktop)[0], 400)
        self._raw_http("PUT", config, body={"allow_remote_launch": False}, headers=desktop)
        # The desktop page would send a prepared launch as it was saved, without showing its text.
        for launch, refused in (("{}", True), (None, False)):
            body = {"session": {"workflow": {"guided_pending_launch": launch}}}
            reply = self._raw_http("PUT", "/api/guided/session", body=body, headers=phone)[2]
            self.assertEqual(reply.get("code") == "REMOTE_LAUNCH_DISABLED", refused, reply)
        for who, path, body in ((phone, f"/api/runs/{run_id}/finalize", {"action": "revise", "note": "Shorter."}),
                                (desktop, "/api/runs/start", {})):
            with self.subTest("still allowed", path=path):
                self.assertNotEqual(self._raw_http("POST", path, body=body, headers=who)[2].get("code"), "REMOTE_LAUNCH_DISABLED")

    def test_the_launch_switch_is_off_for_old_files_and_survives_a_restart(self) -> None:
        path = self.repo / "remote_auth.json"
        path.write_text(json.dumps({"version": 1, "enabled": True, "sessions": []}), encoding="utf-8")
        manager = web_auth.RemoteAuthManager(path)
        self.assertIs(manager.allow_remote_launch, False)
        with patch.object(web_auth, "_write_private_json", side_effect=OSError), self.assertRaises(OSError):
            manager.update_config(allow_remote_launch=True)
        self.assertIs(manager.allow_remote_launch, False)
        manager.update_config(allow_remote_launch=True)
        self.assertIs(web_auth.RemoteAuthManager(path).allow_remote_launch, True)

    def test_non_loopback_peer_cannot_spoof_https_header(self) -> None:
        # Simulate direct non-loopback peer sending forged X-Forwarded-Proto: https without proxy trust.
        handler_cls = web_server._CanvasRequestHandler
        self.server.remote_auth.update_config(enabled=True, allow_plaintext_lan=False)
        fake = handler_cls.__new__(handler_cls)
        fake.server = self.server
        fake.client_address = ("192.168.1.77", 54321)
        fake.headers = {"Host": "192.168.1.10:7860", "X-Forwarded-Proto": "https"}
        self.assertFalse(fake._is_https_request())
        self.assertFalse(fake._transport_allowed())
        self.server.remote_auth.update_config(allow_plaintext_lan=True)
        self.assertTrue(fake._transport_allowed())

    def test_turning_remote_access_off_refuses_other_computers_at_once(self) -> None:
        # The socket keeps its 0.0.0.0 bind until a restart and pairing is off too, so a LAN peer that
        # claims Host: 127.0.0.1 must be refused by its address.
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("VIBEBATON_ALLOW_REMOTE", None)
        self.server.remote_auth.update_config(enabled=True, allow_plaintext_lan=True)
        with patch.object(web_server._CanvasRequestHandler, "_client_ip", return_value="192.168.1.77"):
            self.assertEqual(self._raw_http("GET", "/api/runs")[0], 401)
            self.server.remote_auth.update_config(enabled=False)
            for method, path in (("GET", "/api/runs"), ("GET", "/api/health"), ("GET", "/"), ("OPTIONS", "/api/runs"),
                                 ("POST", "/api/runs/run-1/resolve")):
                with self.subTest(method=method, path=path):
                    status, _, body = self._raw_http(method, path, body={} if method == "POST" else None)
                    self.assertEqual((status, body), (403, {"error": "Remote access is off"}))
            # The documented opt-in for an open network keeps working.
            os.environ["VIBEBATON_ALLOW_REMOTE"] = "1"
            self.assertEqual(self._raw_http("GET", "/api/runs")[0], 200)
            del os.environ["VIBEBATON_ALLOW_REMOTE"]
        self.assertEqual(self._raw_http("GET", "/api/runs")[0], 200)

    def test_turning_remote_access_off_ends_a_stream_already_open(self) -> None:
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("VIBEBATON_ALLOW_REMOTE", None)
        self.server.remote_auth.update_config(enabled=True, allow_plaintext_lan=True)
        code = self.server.remote_auth.create_pairing_code("http://192.168.1.10:7860")["pairing_code"]
        token, _ = self.server.remote_auth.exchange_pairing_code(code, client_ip="192.168.1.77")
        with patch.object(web_server._CanvasRequestHandler, "_client_ip", return_value="192.168.1.77"):
            request = Request(self.base + "/api/runs/stream", headers={"Cookie": f"{web_auth.COOKIE_NAME}={token}"})
            with urlopen(request, timeout=6) as stream:
                self.assertEqual(stream.readline(), b"event: snapshot\n")
                self.server.remote_auth.update_config(enabled=False)
                stream.read()  # Times out if the server keeps the stream open.

    def _pair_remote_phone(self) -> tuple[dict[str, str], dict[str, str]]:
        _, headers, _ = self._raw_http("PUT", "/api/remote-auth/config", body={"enabled": True})
        desktop = {"Cookie": headers["set-cookie"].split(";", 1)[0]}
        tunnel = {
            "X-Forwarded-For": "203.0.113.10",
            "X-Forwarded-Proto": "https",
            "Host": "studio.example.com",
            "Origin": "https://studio.example.com",
        }
        _, _, pair = self._raw_http(
            "POST", "/api/remote-auth/pair", body={"base_url": "https://studio.example.com"}, headers=desktop,
        )
        status, login_headers, _ = self._raw_http(
            "POST", "/api/remote-auth/login", body={"code": pair["pairing_code"]}, headers=tunnel,
        )
        self.assertEqual(status, 200)
        phone = {**tunnel, "Cookie": login_headers["set-cookie"].split(";", 1)[0]}
        return desktop, phone

    def test_paired_device_cannot_modify_opencode_settings(self) -> None:
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        os.environ.pop("OPENCODE_API_KEY", None)
        credentials.save_credentials(
            {"OPENCODE_API_KEY": "sk-opencode-host-secret"},
            credentials_path=self.server.credentials_write_path(),
        )
        desktop, phone = self._pair_remote_phone()

        with patch("vibebaton.opencode_api.fetch_me", return_value={"email": "host@example.com"}):
            st_remote, _, body_remote = self._raw_http(
                "PUT", "/api/opencode/settings", body={"api_key": ""}, headers=phone,
            )
            self.assertEqual(st_remote, 403, body_remote)
            self.assertEqual(body_remote.get("code"), "LOCAL_DESKTOP_ONLY")
            self.assertEqual(
                opencode_api.resolve_opencode_api_key(self.server.credentials_path),
                "sk-opencode-host-secret",
            )

            st_desktop, _, body_desktop = self._raw_http(
                "PUT", "/api/opencode/settings", body={"api_key": "sk-opencode-desktop-updated"}, headers=desktop,
            )
            self.assertEqual(st_desktop, 200, body_desktop)
            self.assertTrue(body_desktop.get("configured"))
            self.assertEqual(
                opencode_api.resolve_opencode_api_key(self.server.credentials_path),
                "sk-opencode-desktop-updated",
            )

    def test_paired_device_cannot_restore_workspace_stash(self) -> None:
        local_file = self.repo / "local-stash-note.txt"
        local_file.write_text("desktop local edit\n", encoding="utf-8")
        _git(self.repo, "stash", "push", "-u", "-m", "desktop-only-stash")
        stash_sha = _git(self.repo, "rev-parse", "stash@{0}").strip()
        self.assertFalse(local_file.exists())

        desktop, phone = self._pair_remote_phone()

        # Default allow_remote_finalize=False -> refused as LOCAL_DESKTOP_ONLY, stash untouched.
        st_remote, _, body_remote = self._raw_http(
            "POST", "/api/workspace/stash/restore", body={"stash_sha": stash_sha}, headers=phone,
        )
        self.assertEqual(st_remote, 403, body_remote)
        self.assertEqual(body_remote.get("code"), "LOCAL_DESKTOP_ONLY")
        self.assertFalse(local_file.exists())
        self.assertIn(stash_sha, _git(self.repo, "stash", "list", "--format=%H"))

        # Even with allow_remote_finalize=True, stash restore remains desktop-only.
        st_cfg, _, _ = self._raw_http(
            "PUT", "/api/remote-auth/config", body={"allow_remote_finalize": True}, headers=desktop,
        )
        self.assertEqual(st_cfg, 200)
        st_remote2, _, body_remote2 = self._raw_http(
            "POST", "/api/workspace/stash/restore", body={"stash_sha": stash_sha}, headers=phone,
        )
        self.assertEqual(st_remote2, 403, body_remote2)
        self.assertEqual(body_remote2.get("code"), "LOCAL_DESKTOP_ONLY")
        self.assertFalse(local_file.exists())

        # Local desktop can still restore the stash normally.
        st_desktop, _, body_desktop = self._raw_http(
            "POST", "/api/workspace/stash/restore", body={"stash_sha": stash_sha}, headers=desktop,
        )
        self.assertEqual(st_desktop, 200, body_desktop)
        self.assertTrue(body_desktop.get("restored"))
        self.assertEqual(local_file.read_text(encoding="utf-8"), "desktop local edit\n")

    def test_open_sse_stream_closes_on_revoke_plaintext_disable_and_proxy_remote_off(self) -> None:
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("VIBEBATON_ALLOW_REMOTE", None)
        run_id = self._seed_ready_lineage_run()

        # Control: direct desktop stream stays open and receives updates when remote access is off.
        with urlopen(Request(self.base + "/api/runs/stream"), timeout=6) as stream:
            self.assertEqual(stream.readline(), b"event: snapshot\n")
            while stream.readline().strip():
                pass
            self.server.store.log_event(run_id, "desktop_sse_ping")
            self.assertEqual(stream.readline(), b"event: snapshot\n")

        # 1) Revoking a paired remote session closes its already-open SSE stream.
        desktop, phone = self._pair_remote_phone()
        with urlopen(Request(self.base + "/api/runs/stream", headers=phone), timeout=6) as stream:
            self.assertEqual(stream.readline(), b"event: snapshot\n")
            while stream.readline().strip():
                pass
            st_rev, _, _ = self._raw_http("POST", "/api/remote-auth/revoke", body={}, headers=desktop)
            self.assertEqual(st_rev, 200)
            self.server.store.log_event(run_id, "after_revoke_should_not_push")
            self.assertEqual(stream.read(), b"")

        # 2) Turning remote access off closes an open SSE stream connected via local reverse proxy.
        tunnel = {
            "X-Forwarded-For": "203.0.113.10",
            "X-Forwarded-Proto": "https",
            "Host": "studio.example.com",
            "Origin": "https://studio.example.com",
        }
        _, _, pair2 = self._raw_http(
            "POST", "/api/remote-auth/pair", body={"base_url": "https://studio.example.com"}, headers=desktop,
        )
        st_l2, hdrs_l2, _ = self._raw_http(
            "POST", "/api/remote-auth/login", body={"code": pair2["pairing_code"]}, headers=tunnel,
        )
        self.assertEqual(st_l2, 200)
        phone2 = {**tunnel, "Cookie": hdrs_l2["set-cookie"].split(";", 1)[0]}
        with urlopen(Request(self.base + "/api/runs/stream", headers=phone2), timeout=6) as stream:
            self.assertEqual(stream.readline(), b"event: snapshot\n")
            while stream.readline().strip():
                pass
            self.server.remote_auth.update_config(enabled=False)
            self.server.store.log_event(run_id, "after_proxy_off_should_not_push")
            self.assertEqual(stream.read(), b"")

        # 3) Disabling allow_plaintext_lan closes an open plaintext LAN SSE stream.
        self.server.remote_auth.update_config(enabled=True, allow_plaintext_lan=True)
        code = self.server.remote_auth.create_pairing_code("http://192.168.1.10:7860")["pairing_code"]
        token, _ = self.server.remote_auth.exchange_pairing_code(code, client_ip="192.168.1.77")
        with patch.object(web_server._CanvasRequestHandler, "_client_ip", return_value="192.168.1.77"):
            req = Request(
                self.base + "/api/runs/stream",
                headers={"Cookie": f"{web_auth.COOKIE_NAME}={token}", "Host": "192.168.1.10:7860"},
            )
            with urlopen(req, timeout=6) as stream:
                self.assertEqual(stream.readline(), b"event: snapshot\n")
                while stream.readline().strip():
                    pass
                self.server.remote_auth.update_config(allow_plaintext_lan=False)
                self.server.store.log_event(run_id, "after_lan_off_should_not_push")
                self.assertEqual(stream.read(), b"")

    def test_non_loopback_lan_peer_cannot_spoof_tailscale_host_header(self) -> None:
        handler_cls = web_server._CanvasRequestHandler
        self.server.remote_auth.update_config(enabled=True, allow_plaintext_lan=False)

        def make_fake(client_ip: str, headers: dict[str, str]) -> web_server._CanvasRequestHandler:
            fake = handler_cls.__new__(handler_cls)
            fake.server = self.server
            fake.client_address = (client_ip, 54321)
            fake.headers = headers
            return fake

        # Attack: non-loopback LAN peer spoofing Host: *.ts.net or 100.64.x.x must be blocked.
        self.assertFalse(make_fake("192.168.1.77", {"Host": "spoof.ts.net"})._transport_allowed())
        self.assertFalse(make_fake("192.168.1.77", {"Host": "100.64.0.1:7860"})._transport_allowed())
        # Attack: LAN peer behind local HTTP proxy spoofing leftmost XFF + Host must be blocked.
        self.assertFalse(
            make_fake(
                "127.0.0.1",
                {"Host": "spoof.ts.net", "X-Forwarded-For": "100.64.0.1, 192.168.1.77"},
            )._transport_allowed()
        )

        # Controls: legitimate Tailscale direct IP and local reverse proxy HTTPS / Tailscale XFF remain allowed.
        self.assertTrue(make_fake("100.64.1.9", {"Host": "100.64.1.2:7860"})._transport_allowed())
        self.assertTrue(
            make_fake("127.0.0.1", {"Host": "box.ts.net", "X-Forwarded-Proto": "https"})._transport_allowed()
        )
        self.assertTrue(
            make_fake("127.0.0.1", {"Host": "100.88.12.2:7860", "X-Forwarded-For": "100.88.12.34"})._transport_allowed()
        )

    def test_effective_client_ip_uses_rightmost_xff_and_enforces_login_rate_limit(self) -> None:
        from http.client import HTTPMessage

        handler_cls = web_server._CanvasRequestHandler

        def make_fake(client_ip: str, header_pairs: list[tuple[str, str]]) -> web_server._CanvasRequestHandler:
            fake = handler_cls.__new__(handler_cls)
            fake.server = self.server
            fake.client_address = (client_ip, 54321)
            msg = HTTPMessage()
            for k, v in header_pairs:
                msg.add_header(k, v)
            fake.headers = msg
            return fake

        self.assertEqual(
            make_fake("127.0.0.1", [("X-Forwarded-For", "100.64.0.5")])._effective_client_ip(),
            "100.64.0.5",
        )
        self.assertEqual(
            make_fake("127.0.0.1", [("X-Forwarded-For", "198.51.100.1, 203.0.113.10")])._effective_client_ip(),
            "203.0.113.10",
        )
        self.assertEqual(
            make_fake(
                "127.0.0.1",
                [("X-Forwarded-For", "198.51.100.1"), ("X-Forwarded-For", "203.0.113.10")],
            )._effective_client_ip(),
            "203.0.113.10",
        )
        self.assertEqual(
            make_fake("127.0.0.1", [("X-Forwarded-For", "100.64.0.5, not-an-ip")])._effective_client_ip(),
            "127.0.0.1",
        )

        # End-to-end login rate limit behind local reverse proxy cannot be bypassed by rotating leftmost XFF.
        _, headers, _ = self._raw_http("PUT", "/api/remote-auth/config", body={"enabled": True})
        desktop = {"Cookie": headers["set-cookie"].split(";", 1)[0]}
        self._raw_http(
            "POST", "/api/remote-auth/pair", body={"base_url": "https://studio.example.com"}, headers=desktop,
        )
        statuses = []
        for idx in range(3):
            st, _, _ = self._raw_http(
                "POST",
                "/api/remote-auth/login",
                body={"code": "AAAA-BBBB-CCCC"},
                headers={
                    "X-Forwarded-For": f"198.51.100.{idx + 1}, 203.0.113.10",
                    "X-Forwarded-Proto": "https",
                    "Host": "studio.example.com",
                    "Origin": "https://studio.example.com",
                },
            )
            statuses.append(st)
        self.assertEqual(statuses, [401, 401, 429])

        # Control: a distinct real client IP is not rate-limited by the attacker's failures.
        st_other, _, _ = self._raw_http(
            "POST",
            "/api/remote-auth/login",
            body={"code": "AAAA-BBBB-CCCC"},
            headers={
                "X-Forwarded-For": "203.0.113.99",
                "X-Forwarded-Proto": "https",
                "Host": "studio.example.com",
                "Origin": "https://studio.example.com",
            },
        )
        self.assertEqual(st_other, 401)

    def test_paired_device_cannot_probe_cli_scan_path_or_modify_host_settings(self) -> None:
        desktop, phone = self._pair_remote_phone()

        st_scan_path, _, body_scan_path = self._raw_http(
            "POST", "/api/cli-registry/scan", body={"repo_path": str(self.repo)}, headers=phone,
        )
        self.assertEqual(st_scan_path, 403, body_scan_path)
        self.assertEqual(body_scan_path.get("code"), "LOCAL_DESKTOP_ONLY")

        with patch.object(web_server, "_run_cli_registry_scan", return_value=(200, {"clis": []})):
            st_scan_active, _, body_scan_active = self._raw_http(
                "POST", "/api/cli-registry/scan", body={}, headers=phone,
            )
        self.assertEqual(st_scan_active, 200, body_scan_active)

        st_anth, _, body_anth = self._raw_http(
            "PUT", "/api/anthropic-workspace", body={"workspace_id": "wrkspc_01AbCdEfGhJkLmNp"}, headers=phone,
        )
        self.assertEqual(st_anth, 403, body_anth)
        self.assertEqual(body_anth.get("code"), "LOCAL_DESKTOP_ONLY")

        st_settings, _, body_settings = self._raw_http(
            "PUT", "/api/studio-settings", body={"show_console_on_launch": True}, headers=phone,
        )
        self.assertEqual(st_settings, 403, body_settings)
        self.assertEqual(body_settings.get("code"), "LOCAL_DESKTOP_ONLY")

        st_anth_ok, _, _ = self._raw_http(
            "PUT", "/api/anthropic-workspace", body={"workspace_id": "wrkspc_01AbCdEfGhJkLmNp"}, headers=desktop,
        )
        self.assertEqual(st_anth_ok, 200)
        st_settings_ok, _, _ = self._raw_http(
            "PUT", "/api/studio-settings", body={"show_console_on_launch": True}, headers=desktop,
        )
        self.assertEqual(st_settings_ok, 200)

    def test_expected_workspace_query_checked_after_remote_auth_and_desktop_only_guards(self) -> None:
        _desktop, phone = self._pair_remote_phone()
        tunnel_unauth = {
            "X-Forwarded-For": "203.0.113.10",
            "X-Forwarded-Proto": "https",
            "Host": "studio.example.com",
            "Origin": "https://studio.example.com",
        }
        st_unauth, _, body_unauth = self._raw_http(
            "GET", "/api/runs?expected_workspace=invalid", headers=tunnel_unauth,
        )
        self.assertEqual(st_unauth, 401, body_unauth)
        self.assertEqual(body_unauth.get("code"), "AUTH_REQUIRED")

        lan_unauth = {
            "X-Forwarded-For": "192.168.1.50",
            "Host": "192.168.1.10:7860",
        }
        st_lan, _, body_lan = self._raw_http(
            "GET", "/api/runs?expected_workspace=invalid", headers=lan_unauth,
        )
        self.assertEqual(st_lan, 403, body_lan)
        self.assertEqual(body_lan.get("code"), "PLAINTEXT_LAN_DISABLED")

        st_desktop_only, _, body_desktop_only = self._raw_http(
            "POST", "/api/workspace/open?expected_workspace=invalid", body={}, headers=phone,
        )
        self.assertEqual(st_desktop_only, 403, body_desktop_only)
        self.assertEqual(body_desktop_only.get("code"), "LOCAL_DESKTOP_ONLY")

    def test_pair_returns_409_when_remote_auth_disabled_mid_request(self) -> None:
        status, headers, _ = self._raw_http("PUT", "/api/remote-auth/config", body={"enabled": True})
        self.assertEqual(status, 200)
        desktop = {"Cookie": headers["set-cookie"].split(";", 1)[0]}

        orig_create = self.server.remote_auth.create_pairing_code

        def disable_then_create(base_url: str) -> dict:
            self.server.remote_auth.update_config(enabled=False)
            return orig_create(base_url)

        with patch.object(self.server.remote_auth, "create_pairing_code", side_effect=disable_then_create):
            st_pair, _, body_pair = self._raw_http(
                "POST",
                "/api/remote-auth/pair",
                body={"base_url": "https://studio.example.com"},
                headers=desktop,
            )
        self.assertEqual(st_pair, 409, body_pair)
        self.assertEqual(body_pair.get("code"), "REMOTE_AUTH_DISABLED")
        self.assertIsNone(self.server.remote_auth._pending_pairing)


if __name__ == "__main__":
    unittest.main()
