"""One slow, distant or long-running client must not hold up the others."""

from __future__ import annotations

import gzip
import json
import socket
import tempfile
import time
from pathlib import Path
from urllib.request import Request, urlopen

from tests.test_guided_api import GuidedApiTestCase
from vibebaton import web_server


class SlowBodyTests(GuidedApiTestCase):
    def test_a_client_that_stalls_while_sending_never_holds_the_launch_lock(self) -> None:
        store = self.server.store
        store.create_run(self.repo, self.repo / ".baton" / "00_RFC.md", run_id="run-1")
        for route in ("control", "approval-policy", "resolve", "retry"):
            with self.subTest(route=route), socket.create_connection(self.server.server_address, timeout=5) as phone:
                phone.sendall(f"POST /api/runs/run-1/{route} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                              "Content-Type: application/json\r\nContent-Length: 40\r\n\r\n{".encode())
                time.sleep(0.3)  # The handler is now waiting for the rest of the body.
                free = self.server._launch_lock.acquire(timeout=1)
                if free:
                    self.server._launch_lock.release()
                self.assertTrue(free, "The stalled request holds the lock every launch and decision needs")


class StreamSizeTests(GuidedApiTestCase):
    def test_the_stream_sends_only_the_latest_events_and_telemetry_still_counts_all(self) -> None:
        store = self.server.store
        store.create_run(self.repo, self.repo / ".baton" / "00_RFC.md", run_id="run-1")
        for index in range(web_server.STREAM_EVENT_LIMIT + 60):
            store.log_event("run-1", "note", message=f"event {index}")
        everything = store.get_events("run-1", limit=-1)
        with urlopen(self.base + "/api/runs/stream?once=1", timeout=10) as stream:
            snapshot = json.loads(stream.read().decode().split("data: ", 1)[1])
        self.assertEqual([event["id"] for event in snapshot["events"]],
                         [event["id"] for event in everything[-web_server.STREAM_EVENT_LIMIT:]])
        # The full history stays available to callers that ask for the run itself.
        with urlopen(self.base + "/api/runs/run-1", timeout=10) as response:
            full = json.load(response)
        self.assertEqual(len(full["events"]), len(everything))
        self.assertEqual(snapshot["human_interventions"], full["human_interventions"])


class StaticCompressionTests(GuidedApiTestCase):
    def fetch(self, path: str, encoding: str | None) -> tuple[dict[str, str], bytes]:
        headers = {} if encoding is None else {"Accept-Encoding": encoding}
        with urlopen(Request(self.base + path, headers=headers), timeout=10) as response:
            return {name.lower(): value for name, value in response.headers.items()}, response.read()

    def test_text_files_are_compressed_only_for_clients_that_accept_it(self) -> None:
        self.server.static_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        assets = self.server.static_dir / "assets"
        assets.mkdir()
        script, picture = b"export const value = 1;\n" * 400, bytes(range(256)) * 20
        (assets / "app-1.js").write_bytes(script)
        (assets / "logo-1.png").write_bytes(picture)
        (assets / "tiny-1.js").write_bytes(b"1")

        headers, body = self.fetch("/assets/app-1.js", "br, gzip;q=0.8")
        self.assertEqual(headers["content-encoding"], "gzip")
        self.assertEqual(headers["vary"], "Accept-Encoding")
        self.assertEqual(int(headers["content-length"]), len(body))
        self.assertLess(len(body), len(script) // 10)
        self.assertEqual(gzip.decompress(body), script)
        self.assertIn("immutable", headers["cache-control"])
        for path, encoding, expected in (("/assets/app-1.js", None, script), ("/assets/app-1.js", "gzip;q=0", script),
                                         ("/assets/app-1.js", "gzip; q=0.0", script),
                                         ("/assets/logo-1.png", "gzip", picture), ("/assets/tiny-1.js", "gzip", b"1")):
            with self.subTest(path=path, encoding=encoding):
                headers, body = self.fetch(path, encoding)
                self.assertNotIn("content-encoding", headers)
                self.assertEqual(body, expected)

        # A rebuilt file under the same name is never answered from an older copy.
        changed = script + b"export const more = 2;\n"
        (assets / "app-1.js").write_bytes(changed)
        self.assertEqual(gzip.decompress(self.fetch("/assets/app-1.js", "gzip")[1]), changed)
