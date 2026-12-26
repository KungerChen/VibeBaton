"""Phase 31 M2. Run python tests/test_model_upgrades_api.py UpgradeContractTests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from tests import test_model_lines as lines
from tests import test_web_server as web
from vibebaton import model_catalog as catalog
from vibebaton.model_catalog import UpgradeUse
from vibebaton import web_server, studio_settings

SOL = "model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol"
OPUS = "model-upgrade:claude_sub:claude-opus-5-5->claude-opus-5-6"
QUERY = "/api/models/upgrades"
EDIT = "/api/config/role-models"
SYNC = "/api/models/catalog/sync"



class UpgradeApiCase(web.WebServerTestCase):
    """Temporary TOML repo, loopback HTTP, fake daemon and provider checks from WebServerTestCase."""

    def setUp(self):
        lines.IsolatedCatalogCase.setUp(self)
        os.environ.update(HOME=str(self.root), USERPROFILE=str(self.root))
        self.now_fn = Mock(return_value=1_800_000_000.0)
        self.models = lines.sample_models()
        self.cli_models = deepcopy(lines.SAMPLE["cli_models"])
        # A real CLI list filters the catalog. Keep the configured source addressable.
        self.cli_models["codex_sub"]["gpt-6.2-sol"] = ["high"]
        self.entered = threading.Event()
        self.release = threading.Event()
        super().setUp()
        self.addCleanup(self.release.set)
        self.seed_cache()

    def _create_server(self):
        self.cache = self.root / ".vibebaton" / "model_catalog_cache.json"
        self.cache.parent.mkdir(exist_ok=True)
        self.credentials_path = self.cache.with_name("credentials.json")
        self.enterContext(patch.object(catalog, "DEFAULT_CATALOG_CACHE_PATH", str(self.cache)))
        server = super()._create_server()
        server.cli_model_probe = Mock(return_value=self.cli_models)
        server.cli_speed_probe = Mock(return_value=deepcopy(lines.SAMPLE["cli_speeds"]))
        server.cli_declared_probe = Mock(return_value={})
        server.vendor_model_probe = Mock(return_value=[])
        server.pricing_fetcher = Mock(return_value={
            row["id"]: {"litellm_provider": "anthropic" if row["family"] == "claude" else row["family"]}
            for row in lines.SAMPLE["synced"]
        })
        return server

    def seed_cache(self, **changes):
        data = {
            "models": [m for m in self.models if m["status"] == "synced"],
            "cli_models": self.cli_models, "retired_ids": [], "cli_declared": {}, "feed_efforts": {},
            "cli_speeds": lines.SAMPLE["cli_speeds"], "fetched_at": self.now_fn(),
            **changes,
        }
        self.cache.write_text(json.dumps(data), encoding="utf-8")
        catalog._catalog_snapshot.cache_clear()

    def blocked_probe(self):
        """Assign to server.cli_model_probe.side_effect, wait on entered, then set release."""
        self.entered.set()
        if not self.release.wait(timeout=10):
            raise TimeoutError("test did not release CLI probe")
        return self.cli_models

    def local_refresh_kwargs(self):
        """Override even probe defaults bound at import time for direct catalog calls."""
        return {
            "cache_path": self.cache, "now_fn": self.now_fn, "codex_cache_path": None,
            "cli_probe": self.server.cli_model_probe, "speed_probe": self.server.cli_speed_probe,
            "declared_probe": self.server.cli_declared_probe, "vendor_probe": self.server.vendor_model_probe,
        }

    def fail_write(self, owner, name):
        return self.enterContext(patch.object(owner, name, side_effect=OSError("injected write failure")))

    def _write_project_toml(self, extra_roles: str = "") -> str:
        # Ensure clean non-example content with comment preservation check.
        text = self._replace_roles_in_example(
            "# Keep this user comment intact\n"
            "[roles.bulk_worker]\n"
            'provider = "codex_sub"\n'
            'model = "codex_sub:gpt-6.2-sol@high"\n'
            'fallback = [{provider="codex_sub", model="gpt-6.2-sol@max+fast"}, {provider="claude_sub", model="sonnet@medium"}]\n'
            "[roles.critical_executor]\n"
            'provider = "claude_sub"\n'
            'model = "claude_sub:opus@high"\n'
            + extra_roles
        )
        self.config_path.write_text(text, encoding="utf-8")
        self.server.loader.reload(force=True)
        return text

    def _replace_roles_in_example(self, roles_toml: str) -> str:
        import re

        text = self.example_path.read_text(encoding="utf-8")
        cleaned = re.sub(
            r"(?ms)^\[roles\.(?:critical_executor|bulk_worker)\]\r?\n.*?(?=^\[|\Z)",
            "",
            text,
        )
        if "\n[panel]" in cleaned:
            return cleaned.replace("\n[panel]", f"\n{roles_toml.strip()}\n\n[panel]", 1)
        return cleaned.rstrip() + "\n\n" + roles_toml.strip() + "\n"


class UpgradeContractTests(UpgradeApiCase):
    def test_golden_transition(self):
        uses = [
            UpgradeUse("role", "bulk_worker", "codex_sub:gpt-6.2-sol@max+fast"),
            UpgradeUse("panelist", "ux_copy", "gpt-6.2-sol@low", "codex_sub"),
            UpgradeUse("scene", "backend_core:review:2", "codex_sub:gpt-6.2-sol@high"),
            UpgradeUse("fallback", "bulk_worker:1", "gpt-6.2-sol@high", "codex_sub"),
        ]
        price = {"input_per_1m": 1., "output_per_1m": 2., "cached_input_per_1m": .5}
        prices = {("codex_sub", "gpt-6.2-sol"): price}
        expected = [{
            "fingerprint": "model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol",
            "provider": "codex_sub", "from_model": "gpt-6.2-sol", "to_model": "gpt-6.3-sol",
            "from_label": "GPT-6.2 Sol", "to_label": "GPT-6.3 Sol",
            "availability": "provider_list", "price_from": price, "price_to": None,
            "slots": [
                {"kind": "fallback", "id": "bulk_worker:1", "from_spec": "gpt-6.2-sol@high",
                 "to_spec": "gpt-6.3-sol@medium"},
                {"kind": "panelist", "id": "ux_copy", "from_spec": "gpt-6.2-sol@low",
                 "to_spec": "gpt-6.3-sol@low"},
                {"kind": "role", "id": "bulk_worker", "from_spec": "codex_sub:gpt-6.2-sol@max+fast",
                 "to_spec": "codex_sub:gpt-6.3-sol@medium"},
                {"kind": "scene", "id": "backend_core:review:2", "from_spec": "codex_sub:gpt-6.2-sol@high",
                 "to_spec": "codex_sub:gpt-6.3-sol@medium"},
            ],
        }]
        for order in (uses, uses[::-1]):
            self.assertEqual(catalog.model_upgrades(order, self.models, prices=prices), expected)

    def test_feed_and_exact_provider(self):
        uses = [UpgradeUse("role", role, provider + ":gpt-6.2-astra@high")
                for role, provider in (("bulk_worker", "openai_http"), ("critical_executor", "codex_sub"))]
        rows = catalog.model_upgrades(uses, self.models)
        self.assertEqual([r["fingerprint"] for r in rows], [
            "model-upgrade:codex_sub:gpt-6.2-astra->gpt-6.5-astra",
            "model-upgrade:openai_http:gpt-6.2-astra->gpt-6.5-astra",
        ])
        self.assertEqual([r["availability"] for r in rows], ["feed", "feed"])

    def test_pure_with_mixed_catalog(self):
        models = [*catalog.BUNDLED_MODELS, *(m for m in self.models if m["id"] == "gpt-6.3-sol")]
        original = deepcopy(models)
        uses = [UpgradeUse("role", "bulk_worker", spec) for spec in (
            "claude_sub:opus", "codex_sub:gpt-0-sol", "codex_sub:gpt-6.3-sol",
            "codex_sub:gpt-6.2-sol@high",
        )]
        with patch.object(catalog, "_dsh_patch_efforts", side_effect=AssertionError("file read")):
            rows = catalog.model_upgrades(uses, models)
        self.assertEqual([s["to_spec"] for r in rows for s in r["slots"]], ["codex_sub:gpt-6.3-sol@medium"])
        self.assertEqual(models, original)

    def test_loopback_reads_isolated_cache(self):
        status, _, body = self.get("/api/models/catalog")
        self.assertEqual(status, 200)
        rows = catalog.model_upgrades([UpgradeUse("role", "bulk_worker", "codex_sub:gpt-6.2-sol")],
                                      body["models"])
        self.assertEqual([r["to_model"] for r in rows], ["gpt-6.3-sol"])
        self.server.cli_model_probe.assert_not_called()
        self.server.pricing_fetcher.assert_not_called()

    def test_isolated_refresh_controls(self):
        self.now_fn.return_value += 30
        self.assertEqual(catalog.get_model_catalog(cache_path=self.cache, now_fn=self.now_fn)["cache"]["age_sec"], 30)
        before = self.cache.read_bytes()
        writer = self.fail_write(catalog, "_write_catalog_cache")
        self.server.cli_model_probe.side_effect = self.blocked_probe
        self.server.cli_declared_probe.return_value = {"claude_sub": ["high"]}
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(catalog.refresh_local_catalog, **self.local_refresh_kwargs())
            try:
                self.assertTrue(self.entered.wait(timeout=5))
                writer.assert_not_called()
            finally:
                self.release.set()
            future.result(timeout=5)
        writer.assert_called_once()
        self.assertEqual(self.cache.read_bytes(), before)


class DismissalStoreTests(UpgradeApiCase):
    """Dismissal persistence and limits."""

    def test_load_missing_malformed_and_legacy_returns_empty(self):
        from vibebaton import studio_settings

        self.assertEqual(studio_settings.load_dismissed_model_upgrades(self.credentials_path), [])
        settings_file = studio_settings.settings_path(self.credentials_path)
        settings_file.parent.mkdir(parents=True, exist_ok=True)
        settings_file.write_text("{not-json", encoding="utf-8")
        self.assertEqual(studio_settings.load_dismissed_model_upgrades(self.credentials_path), [])
        studio_settings.save(self.credentials_path, 25, show_console_on_launch=True)
        self.assertEqual(studio_settings.load_dismissed_model_upgrades(self.credentials_path), [])

    def test_dismiss_dedupes_caps_at_200_and_preserves_other_settings(self):
        from vibebaton import studio_settings

        studio_settings.save(self.credentials_path, 45, show_console_on_launch=True)
        alerts_sentinel = self.credentials_path.with_name("dismissed_alerts.json")
        alerts_sentinel.write_text('["keep-me"]', encoding="utf-8")

        for i in range(205):
            studio_settings.dismiss_model_upgrade(
                self.credentials_path,
                f"model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol-{i}",
            )
        # Duplicate and distinct higher target version.
        studio_settings.dismiss_model_upgrade(
            self.credentials_path,
            "model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol-204",
        )
        studio_settings.dismiss_model_upgrade(
            self.credentials_path,
            "model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.4-sol",
        )

        stored = studio_settings.load_dismissed_model_upgrades(self.credentials_path)
        self.assertEqual(len(stored), 200)
        self.assertEqual(len(set(stored)), 200)
        self.assertNotIn("model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol-0", stored)
        self.assertIn("model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol-204", stored)
        self.assertIn("model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.4-sol", stored)
        self.assertEqual(
            studio_settings.load(self.credentials_path),
            {"cli_scan_cache_minutes": 45, "show_console_on_launch": True},
        )
        self.assertEqual(alerts_sentinel.read_text(encoding="utf-8"), '["keep-me"]')


class RefreshCoordinatorTests(UpgradeApiCase):
    """Single-flight coordination and cache freshness."""

    def test_local_refreshed_at_optional_and_independent_from_feed(self):
        # Legacy cache without local_refreshed_at stays valid and treats local refresh as never run.
        snap = catalog.get_model_catalog(cache_path=self.cache, now_fn=self.now_fn, codex_cache_path=None)
        self.assertIsNone(snap["cache"].get("local_refreshed_at"))
        self.now_fn.return_value += 120
        catalog.refresh_local_catalog(**self.local_refresh_kwargs())
        refreshed = catalog.get_model_catalog(cache_path=self.cache, now_fn=self.now_fn, codex_cache_path=None)
        self.assertEqual(refreshed["cache"].get("local_refreshed_at"), 1_800_000_120.0)
        self.assertEqual(refreshed["cache"].get("age_sec"), 120)

    def test_concurrent_feed_preserved_and_sync_does_not_deadlock(self):
        def probe_while_concurrent_feed():
            raw = json.loads(self.cache.read_text(encoding="utf-8"))
            raw["fetched_at"] = 1_800_000_999.0
            self.cache.write_text(json.dumps(raw), encoding="utf-8")
            return self.cli_models

        kwargs = self.local_refresh_kwargs()
        kwargs["cli_probe"] = probe_while_concurrent_feed
        catalog.refresh_local_catalog(**kwargs)
        saved = json.loads(self.cache.read_text(encoding="utf-8"))
        self.assertEqual(saved["fetched_at"], 1_800_000_999.0)

        synced = catalog.sync_model_catalog(
            force=True,
            fetcher=lambda _url, _timeout: {"gpt-6.3-sol": {"litellm_provider": "openai"}},
            **self.local_refresh_kwargs(),
        )
        self.assertTrue(synced["synced"])

    def test_single_flight_nonblocking_reads_and_disable_env(self):
        self.server.cli_model_probe.side_effect = self.blocked_probe
        kwargs = {
            **self.local_refresh_kwargs(),
            "fetcher": self.server.pricing_fetcher,
            "scan_cache_minutes": 0,
        }
        with patch.dict(os.environ, {"VIBEBATON_DISABLE_MODEL_SYNC": "0"}):
            started = catalog.start_background_catalog_refresh(**kwargs)
            self.assertTrue(started)
            try:
                self.assertTrue(self.entered.wait(timeout=5))
                self.assertTrue(catalog.is_catalog_refreshing())
                # Second concurrent background trigger must be rejected immediately.
                self.assertFalse(catalog.start_background_catalog_refresh(**kwargs))
                # Catalog read stays non-blocking while probe is held.
                snap = catalog.get_model_catalog(cache_path=self.cache, now_fn=self.now_fn, codex_cache_path=None)
                self.assertTrue(snap["models"])
                self.assertTrue(snap["cache"].get("refreshing"))
            finally:
                self.release.set()

            # Wait briefly for worker release.
            for _ in range(100):
                if not catalog.is_catalog_refreshing():
                    break
                threading.Event().wait(0.02)
            self.assertFalse(catalog.is_catalog_refreshing())

        with patch.dict(os.environ, {"VIBEBATON_DISABLE_MODEL_SYNC": "1"}):
            self.assertFalse(catalog.start_background_catalog_refresh(**kwargs))


class RoleModelEditTests(UpgradeApiCase):
    """Atomic project edits."""

    def test_atomic_upgrade_preserves_comments_and_rejects_invalid(self):
        import tomllib

        original = self._write_project_toml()
        expected_ws = {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}
        status, payload = web_server.apply_role_model_upgrades(
            self.server,
            {
                "fingerprints": ["model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol"],
                "expected_workspace": expected_ws,
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["changed"])
        updated_text = self.config_path.read_text(encoding="utf-8")
        self.assertIn("# Keep this user comment intact", updated_text)
        parsed = tomllib.loads(updated_text)
        self.assertEqual(parsed["roles"]["bulk_worker"]["model"], "codex_sub:gpt-6.3-sol@medium")
        self.assertEqual(
            parsed["roles"]["bulk_worker"]["fallback"],
            [{"provider": "codex_sub", "model": "gpt-6.3-sol@medium"},
             {"provider": "claude_sub", "model": "sonnet@medium"}],
        )
        self.assertEqual(parsed["roles"]["critical_executor"]["model"], "claude_sub:opus@high")

        # Stale workspace generation rejected without changing file.
        stale_status, _ = web_server.apply_role_model_upgrades(
            self.server,
            {
                "fingerprints": ["model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol"],
                "expected_workspace": {"path": str(self.server.repo_path), "generation": 99999},
            },
        )
        self.assertIn(stale_status, (400, 409))

        # Write failure preserves bytes.
        before_bytes = self.config_path.read_bytes()
        self._write_project_toml()
        before_bytes = self.config_path.read_bytes()
        with patch.object(web_server, "_replace_config_file", side_effect=OSError("disk full")):
            fail_status, _ = web_server.apply_role_model_upgrades(
                self.server,
                {
                    "fingerprints": ["model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol"],
                    "expected_workspace": expected_ws,
                },
            )
        self.assertGreaterEqual(fail_status, 400)
        self.assertEqual(self.config_path.read_bytes(), before_bytes)

        # Example config is skipped cleanly.
        self.config_path.write_bytes(self.example_path.read_bytes())
        self.server.loader.reload(force=True)
        skip_status, skip_payload = web_server.apply_role_model_upgrades(
            self.server,
            {"fingerprints": ["model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol"]},
        )
        self.assertEqual(skip_status, 200)
        self.assertEqual(skip_payload["changed"], [])
        self.assertTrue(skip_payload.get("skipped"))
        self.assertEqual(original.count("# Keep this user comment intact"), 1)


class RoleFallbackOrderTests(UpgradeApiCase):
    """A new try order for one role rearranges what the file has and adds nothing."""

    PRIMARY = {"provider": "codex_sub", "model": "codex_sub:gpt-6.2-sol@high"}
    DEMOTED = {"provider": "codex_sub", "model": "gpt-6.2-sol@high"}
    SONNET = {"provider": "claude_sub", "model": "sonnet@medium"}
    OPUS = {"provider": "claude_sub", "model": "opus@high"}
    FAST = {"provider": "codex_sub", "model": "gpt-6.2-sol@max+fast"}
    ENTRIES = """fallback = [ # tried in this order
    { provider = "claude_sub", model = "sonnet@medium", note = "cheap, fast" },  # own quota
    # this line stays here
    {model='opus@high', "provider"='claude_sub'}, # strongest
    { provider = "codex_sub", model = "gpt-6.2-sol@max+fast" }
] # end
"""

    def write_role(self, fallback=ENTRIES, newline="\n"):
        text = self._replace_roles_in_example(
            '[roles.bulk_worker]\nprovider = "codex_sub"\nmodel = "codex_sub:gpt-6.2-sol@high"  # primary\n' + fallback)
        self.config_path.write_bytes(text.replace("\n", newline).encode("utf8"))
        return text

    def put(self, **body):
        status, _, reply = self.send_json("/api/config/roles/bulk_worker", body, method="PUT")
        return status, reply

    def saved(self):
        return self.config_path.read_bytes().decode("utf8")

    def test_reorder_moves_whole_entries_and_leaves_the_primary_alone(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                text = self.write_role(newline=newline)
                status, reply = self.put(fallback=[self.FAST, self.SONNET, self.OPUS])
                self.assertEqual(status, 200, reply)
                self.assertEqual(reply["role"], {**self.PRIMARY, "fallback": [self.FAST, self.SONNET, self.OPUS]})
                self.assertEqual(self.saved(), text.replace(self.ENTRIES, """fallback = [ # tried in this order
    { provider = "codex_sub", model = "gpt-6.2-sol@max+fast" },
    # this line stays here
    { provider = "claude_sub", model = "sonnet@medium", note = "cheap, fast" },  # own quota
    {model='opus@high', "provider"='claude_sub'} # strongest
] # end
""").replace("\n", newline))

    def test_a_fallback_trades_places_with_the_primary(self):
        text = self.write_role()
        status, reply = self.put(**self.OPUS, fallback=[self.PRIMARY, self.SONNET, self.FAST])
        self.assertEqual(status, 200, reply)
        # Only a primary may name its provider twice; the CLI would get a fallback's model with it.
        self.assertEqual(reply["role"], {**self.OPUS, "fallback": [self.DEMOTED, self.SONNET, self.FAST]})
        self.assertEqual(self.saved(), text.replace(
            'provider = "codex_sub"\nmodel = "codex_sub:gpt-6.2-sol@high"  # primary\n' + self.ENTRIES,
            """provider = "claude_sub"
model = "opus@high"  # primary
fallback = [ # tried in this order
    {model="gpt-6.2-sol@high", "provider"="codex_sub"}, # strongest
    # this line stays here
    { provider = "claude_sub", model = "sonnet@medium", note = "cheap, fast" },  # own quota
    { provider = "codex_sub", model = "gpt-6.2-sol@max+fast" }
] # end
"""))

    def test_a_target_that_only_changes_places_keeps_its_effort(self):
        # The catalog lists no xhigh for this model, so choosing it in the settings would save another effort.
        self.cli_models["codex_sub"]["gpt-6.2-astra"] = ["high"]
        self.seed_cache()
        astra = {"provider": "codex_sub", "model": "gpt-6.2-astra@xhigh"}
        text = self.write_role('fallback = [{provider="codex_sub", model="gpt-6.2-astra@xhigh"}]\n')
        status, reply = self.put(**astra, fallback=[self.PRIMARY])
        self.assertEqual((status, reply["role"]), (200, {**astra, "fallback": [self.DEMOTED]}))
        self.assertEqual(self.put(**self.DEMOTED, fallback=[astra])[0], 200)
        self.assertEqual(self.saved(), text.replace("codex_sub:gpt-6.2-sol", "gpt-6.2-sol"))

    def test_other_ways_to_write_the_array(self):
        other = '"codex_sub:gpt-6.2-sol@low"'  # not a target the engine or the page knows
        for source, expected in (
            ('fallback = [{provider="claude_sub", model="opus@high"}, {provider="claude_sub", model="sonnet@medium"}]\n',
             'fallback = [{provider="claude_sub", model="sonnet@medium"}, {provider="claude_sub", model="opus@high"}]\n'),
            # A comment cannot follow its entry into the middle of a line.
            ('fallback = [{provider="claude_sub", model="opus@high"}, {provider="claude_sub", model="sonnet@medium"} # last\n]\n',
             'fallback = [{provider="claude_sub", model="sonnet@medium"}, {provider="claude_sub", model="opus@high"} # last\n]\n'),
            (f'fallback = [{{provider="claude_sub", model="opus@high"}}, {other}, {{provider="claude_sub", model="sonnet@medium"}}]\n',
             f'fallback = [{{provider="claude_sub", model="sonnet@medium"}}, {other}, {{provider="claude_sub", model="opus@high"}}]\n'),
        ):
            with self.subTest(source=source):
                text = self.write_role(source)
                status, reply = self.put(fallback=[self.SONNET, self.OPUS])
                self.assertEqual(status, 200, reply)
                self.assertEqual(self.saved(), text.replace(source, expected))

    def test_a_target_is_used_as_often_as_the_file_has_it(self):
        twice = 'fallback = [{provider="claude_sub", model="opus@high"}, {provider="claude_sub", model="opus@high"}]\n'
        text = self.write_role(twice)
        status, reply = self.put(**self.OPUS, fallback=[self.OPUS, self.PRIMARY])
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["role"], {**self.OPUS, "fallback": [self.OPUS, self.DEMOTED]})
        self.assertNotEqual(self.saved(), text)
        before = self.saved()
        self.assertEqual(self.put(fallback=[self.OPUS, self.OPUS])[0], 409)
        self.assertEqual(self.saved(), before)

    def test_only_the_targets_of_the_file_are_accepted(self):
        new = {"provider": "claude_sub", "model": "haiku"}
        self.write_role()
        before = self.saved()
        for body in (
            {"fallback": [self.FAST, self.SONNET, new]},
            {"fallback": [self.FAST, self.SONNET]},
            {"fallback": [self.FAST, self.SONNET, self.OPUS, self.OPUS]},
            {"fallback": [self.PRIMARY, self.SONNET, self.FAST]},
            {**new, "fallback": [self.FAST, self.SONNET, self.OPUS]},
            {"provider": "claude_sub", "fallback": [self.FAST, self.SONNET, self.OPUS]},
        ):
            with self.subTest(body=body):
                status, reply = self.put(**body)
                self.assertEqual((status, reply["code"]), (409, "ROLE_CHANGED"))
                self.assertEqual(self.saved(), before)
        # The page still shows three targets after one was removed by hand.
        self.write_role('fallback = [{provider="claude_sub", model="opus@high"}]\n')
        before = self.saved()
        self.assertEqual(self.put(fallback=[self.FAST, self.SONNET, self.OPUS])[1]["code"], "ROLE_CHANGED")
        self.assertEqual(self.saved(), before)

    def test_a_change_to_a_primary_that_was_replaced_is_refused(self):
        self.write_role()
        before = self.saved()
        change = {"model": "gpt-6.2-sol@low"}
        status, reply = self.put(**change, expected=self.OPUS)
        self.assertEqual((status, reply["code"], self.saved()), (409, "ROLE_CHANGED", before))
        self.assertEqual(self.put(**change, expected=self.PRIMARY)[0], 200)

    def test_malformed_requests_and_array_tables_are_refused(self):
        self.write_role()
        before = self.saved()
        for body in ({}, {"provider": "claude_sub"}, {"fallback": None}, {"fallback": "opus"}, {"fallback": ["claude_sub:opus@high"]},
                     {"fallback": [{"provider": "claude_sub"}]}, {"fallback": [{**self.OPUS, "note": "x"}]},
                     {"fallback": [{"provider": "claude_sub", "model": 5}]}, {"model": "", "fallback": [self.FAST, self.SONNET, self.OPUS]}):
            with self.subTest(body=body):
                self.assertEqual(self.put(**body)[0], 400)
                self.assertEqual(self.saved(), before)
        self.write_role('[[roles.bulk_worker.fallback]]\nprovider = "claude_sub"\nmodel = "opus@high"\n'
                        '[[roles.bulk_worker.fallback]]\nprovider = "claude_sub"\nmodel = "sonnet@medium"\n')
        before = self.saved()
        status, reply = self.put(fallback=[self.SONNET, self.OPUS])
        self.assertEqual(status, 400)
        self.assertIn("inline fallback arrays", reply["error"])
        self.assertEqual(self.saved(), before)

    def test_the_packaged_example_is_saved_as_the_project_configuration(self):
        self.config_path.unlink()
        self.server.loader = web_server.HotReloadConfig(self.example_path)
        example = self.example_path.read_bytes()
        backup = [{"provider": "codex_sub", "model": "gpt-6.2-sol@max"},
                  {"provider": "dsh_opencode", "model": "deepseek-v4.1-flash@max"}]
        status, reply = self.put(fallback=backup)
        self.assertEqual(status, 200, reply)
        self.assertEqual((reply["role"]["fallback"], reply["config_path"]), (backup, str(self.config_path)))
        self.assertEqual(self.example_path.read_bytes(), example)
        self.assertIn(b"# VibeBaton Configuration", self.config_path.read_bytes())


class DoctorUpgradeTests(UpgradeApiCase):
    """Project diagnosis."""

    def test_doctor_lists_primary_and_fallback_successors_readonly(self):
        import argparse
        import contextlib
        import io
        from vibebaton import cli

        text = self._replace_roles_in_example(
            "[roles.critical_executor]\n"
            'provider = "claude_sub"\n'
            'model = "claude_sub:opus@high"\n'
            "[roles.bulk_worker]\n"
            'provider = "codex_sub"\n'
            'model = "codex_sub:gpt-6.2-sol@high"\n'
            'fallback = [{provider="codex_sub", model="gpt-6.2-astra@high"}, {provider="codex_sub", model="custom-local-model"}]\n'
        )
        self.config_path.write_text(text, encoding="utf-8")
        self.cli_models["codex_sub"]["gpt-6.2-astra"] = ["high"]
        self.seed_cache()
        buf = io.StringIO()
        with (contextlib.redirect_stdout(buf),
              patch.object(cli, "check_provider_binary", return_value={"ok": True, "binary": "stub", "detail": ""}),
              patch("vibebaton.http_provider.probe_http_provider", return_value=(True, ""))):
            rc = cli.cmd_doctor(argparse.Namespace(repo=str(self.repo), config=None, role=None))
        self.assertEqual(rc, 0)
        out = buf.getvalue().split("Model Upgrades:")[1]
        self.assertIn("gpt-6.3-sol", out)
        self.assertIn("bulk_worker (fallback 1)", out)
        self.assertIn("gpt-6.4-astra", out)
        self.assertNotIn("gpt-6.5-astra", out)
        self.assertNotIn("custom-local-model", out)
        cfg = self.server.loader.reload(force=True)
        lineup = {"roles": {name: role.provider for name, role in cfg.roles.items()}, "model_overrides": {}}
        fingerprint = "model-upgrade:codex_sub:gpt-6.2-astra->gpt-6.4-astra"
        status, _, reply = self.send_json(QUERY, {"lineup": lineup})
        self.assertEqual(status, 200, reply)
        self.assertIn(fingerprint, [u["fingerprint"] for u in reply["upgrades"]])
        with patch.object(web_server._CanvasRequestHandler, "_preflight", return_value=(None, [])):
            status, _, launch = self.send_json("/api/runs/start", {"rfc_markdown": "# Test", "lineup": lineup})
        self.assertEqual(status, 201, launch)
        events = self.server.store.get_events(launch["run_id"])
        self.assertTrue(any(fingerprint in e["payload_json"] for e in events if e["kind"] == "model_upgrade_available"))
        request = {"fingerprints": [fingerprint], "expected_workspace": {
            "path": str(self.repo), "generation": self.server.workspace_generation}}
        self.assertEqual(self.send_json(EDIT, request)[2], {"changed": [fingerprint]})
        self.server.cli_model_probe.assert_not_called()
        self.server.pricing_fetcher.assert_not_called()


class RunUpgradeEventTests(UpgradeApiCase):
    """Read-only run creation checks."""

    def _init_git_repo(self) -> Path:
        import subprocess

        rfc = self.repo / "RFC.md"
        rfc.write_text("# Test RFC\n", encoding="utf-8")
        text = self._replace_roles_in_example(
            "[roles.critical_executor]\n"
            'provider = "claude_sub"\n'
            'model = "claude_sub:opus@high"\n'
            "[roles.bulk_worker]\n"
            'provider = "codex_sub"\n'
            'model = "codex_sub:gpt-6.2-sol@high"\n'
            'fallback = [{provider="codex_sub", model="gpt-6.2-sol@max"}]\n'
        )
        self.config_path.write_text(text, encoding="utf-8")
        self.server.loader.reload(force=True)
        for cmd in (
            ["git", "init", "-b", "main"],
            ["git", "config", "user.email", "test@example.com"],
            ["git", "config", "user.name", "Test User"],
            ["git", "add", "."],
            ["git", "commit", "-m", "init"],
        ):
            subprocess.run(cmd, cwd=self.repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return rfc

    def test_cli_mcp_direct_and_studio_record_without_replacing_models(self):
        import argparse
        from vibebaton import cli, mcp_server, workflow_recommend
        from vibebaton.schemas import RunStatus

        rfc = self._init_git_repo()
        # Keep the reviewer's Astra fallback visible when the Sol transition is dismissed.
        self.cli_models["codex_sub"]["gpt-6.2-astra"] = ["xhigh"]
        self.seed_cache()
        before = self.config_path.read_bytes()
        store = self.server.store
        spec = "codex_sub:gpt-6.2-sol@high"
        overrides = {"bulk_worker": spec, "critical_executor": "claude_sub:opus-5.5@high"}
        roles = {name: role.provider for name, role in self.server.loader.current.roles.items()}
        self.enterContext(patch.object(cli.cli_registry, "scan_host_clis"))
        self.enterContext(patch.object(workflow_recommend, "build_readiness_snapshot"))
        self.enterContext(patch.object(workflow_recommend, "provider_hints"))
        self.enterContext(patch.object(workflow_recommend, "evaluate_role_readiness",
                                       return_value=web_server.RoleReadiness()))
        self.enterContext(patch.object(web_server._CanvasRequestHandler, "_preflight", return_value=(None, [])))
        for module in (cli, mcp_server):
            self.enterContext(patch.object(module, "_spawn_detached_daemon", return_value=4242))

        def launch(entry):
            if entry.startswith("cli"):
                args = argparse.Namespace(repo=str(self.repo), rfc=rfc.name, config=None, plan=None,
                                          mode="overnight", override=[f"{k}={v}" for k, v in overrides.items()], detach=True)
                self.assertEqual(cli.cmd_run(args), 0)
                return store.list_runs()[0]["id"]
            payload = {"rfc_path": rfc.name, "model_overrides": overrides}
            if entry.startswith("mcp"):
                return mcp_server.VibeBatonMCPServer(self.repo).dispatch_tool("baton_start", payload)["run_id"]
            if entry == "studio":
                payload = {"rfc_path": rfc.name, "lineup": {"roles": roles, "model_overrides": overrides}}
            status, _, body = self.send_json("/api/runs/start", payload)
            self.assertEqual(status, 201, body)
            return body["run_id"]

        for entry in ("cli", "mcp", "direct", "studio", "cli-local", "mcp-local", "cli-muted", "mcp-muted"):
            with self.subTest(entry=entry):
                if entry == "cli-muted":
                    self.assertEqual(self.send_json(QUERY + "/dismiss", {"fingerprints": [SOL]})[0], 200)
                if "-" in entry:
                    with patch.object(cli, "is_git_repository", return_value=False), \
                            patch.object(mcp_server, "is_git_repository", return_value=False):
                        rid = launch(entry)
                else:
                    rid = launch(entry)
                store.update_run_status(rid, RunStatus.COMPLETED)
                events = [e for e in store.get_events(rid) if e["kind"] == "model_upgrade_available"]
                self.assertEqual(len(events), 1)
                upgrades = json.loads(events[0]["payload_json"])["upgrades"]
                self.assertTrue(any(u["from_model"] == "gpt-6.2-astra" for u in upgrades))
                self.assertIn(OPUS, {u["fingerprint"] for u in upgrades})
                self.assertEqual(SOL in {u["fingerprint"] for u in upgrades}, not entry.endswith("-muted"))
                self.assertEqual(json.loads(store.get_run(rid)["model_overrides_json"])["bulk_worker"], spec)
                self.assertEqual(self.config_path.read_bytes(), before)
        self.server.cli_model_probe.assert_not_called()
        self.server.pricing_fetcher.assert_not_called()

    def test_cli_panel_uses_selected_members(self):
        import argparse
        from vibebaton import cli, panel, workflow_recommend
        from vibebaton.schemas import RunStatus

        rfc = self._init_git_repo()
        self.cli_models["codex_sub"]["gpt-6.2-astra"] = ["high"]
        self.seed_cache()
        models = [m for m in catalog.get_model_catalog()["models"]
                  if m["id"] in ("gpt-6.2-astra", "gpt-6.2-sol", "claude-opus-5-5")]
        snapshot = lines.readiness(models, "codex_sub", "claude_sub")
        text = self.config_path.read_text(encoding="utf8").split("[[panel.members]]")[0]
        self.config_path.write_text(text, encoding="utf8")
        saved = [{"id": seat, "provider": provider, "model": model} for seat, provider, model in (
            ("ux", "claude_sub", "claude-opus-5-5"),
            ("visual", "codex_sub", "gpt-6.2-astra"),
            ("safety", "codex_sub", "gpt-6.2-sol"),
        )]
        self.credentials_path.with_name("lineup_profiles.json").write_text(
            json.dumps({"last_used": {"panelists": saved}}), encoding="utf8")
        self.enterContext(patch.object(cli.cli_registry, "scan_host_clis"))
        self.enterContext(patch.object(workflow_recommend, "build_readiness_snapshot", return_value=snapshot))
        self.enterContext(patch.object(workflow_recommend, "provider_hints"))
        self.enterContext(patch.object(workflow_recommend, "evaluate_role_readiness", return_value=web_server.RoleReadiness()))
        self.enterContext(patch.object(cli, "_spawn_detached_daemon", return_value=4242))
        self.enterContext(patch.object(panel, "read_panel_ranking", return_value=None))
        for source in ("auto", "last_used"):
            args = argparse.Namespace(repo=str(self.repo), rfc=rfc.name, config=None, plan=None,
                                      mode="panel", override=[], detach=True, auto_panel=source == "auto")
            self.assertEqual(cli.cmd_run(args), 0)
            store = self.server.store
            rid = store.list_runs()[0]["id"]
            events = [e for e in store.get_events(rid) if e["kind"] == "model_upgrade_available"]
            self.assertEqual(len(events), 1)
            slots = {(s["id"], u["from_model"]) for u in json.loads(events[0]["payload_json"])["upgrades"]
                     for s in u["slots"] if s["kind"] == "panelist"}
            plan = next(json.loads(e["payload_json"]) for e in store.get_events(rid)
                        if e["kind"] == "panel_team_selected")
            self.assertEqual(plan["source"], source)
            expected = {(m["id"], m["model"].split("@")[0]) for m in plan["members"]}
            self.assertTrue(expected)
            self.assertEqual(slots, expected)
            store.update_run_status(rid, RunStatus.COMPLETED)

    def test_create_run_records_single_upgrade_event_and_respects_dismissal(self):
        from vibebaton import engine, studio_settings
        from vibebaton.schemas import RunStatus

        rfc = self._init_git_repo()
        eng = engine.OrchestrationEngine(
            self.server.repo_path,
            self.server.loader,
            self.server.store,
            credentials_path=self.credentials_path,
        )
        rid1 = eng.create_run(rfc, model_overrides={"bulk_worker": "codex_sub:gpt-6.2-sol@high"})
        events1 = [e for e in self.server.store.get_events(rid1) if e["kind"] == "model_upgrade_available"]
        self.assertEqual(len(events1), 1)
        payload1 = json.loads(events1[0]["payload_json"])
        fps = [u["fingerprint"] for u in payload1.get("upgrades", [])]
        self.assertIn("model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol", fps)

        for fp in fps:
            studio_settings.dismiss_model_upgrade(self.credentials_path, fp)
        self.server.store.update_run_status(rid1, RunStatus.COMPLETED)
        rid2 = eng.create_run(rfc, model_overrides={"bulk_worker": "codex_sub:gpt-6.2-sol@high"})
        events2 = [e for e in self.server.store.get_events(rid2) if e["kind"] == "model_upgrade_available"]
        self.assertEqual(events2, [])

        # Missing cache does not block run creation.
        self.server.store.update_run_status(rid2, RunStatus.COMPLETED)
        self.cache.unlink()
        catalog._catalog_snapshot.cache_clear()
        rid3 = eng.create_run(rfc, model_overrides={"critical_executor": "claude_sub:claude-opus-4-6"})
        events = [e for e in self.server.store.get_events(rid3) if e["kind"] == "model_upgrade_available"]
        self.assertEqual(len(events), 1)
        self.assertIn("model-upgrade:claude_sub:claude-opus-4-6->claude-opus-5-5", events[0]["payload_json"])
        self.assertFalse(self.cache.exists())
        self.server.cli_model_probe.assert_not_called()
        self.server.pricing_fetcher.assert_not_called()

    def test_panel_mode_includes_synthesizer_and_respects_dismissal(self):
        from vibebaton import engine, studio_settings
        from vibebaton.schemas import RunStatus

        rfc = self._init_git_repo()
        text = self._replace_roles_in_example(
            "[roles.critical_executor]\n"
            'provider = "claude_sub"\n'
            'model = "claude_sub:opus@high"\n'
            "[roles.bulk_worker]\n"
            'provider = "codex_sub"\n'
            'model = "codex_sub:gpt-6.3-sol@medium"\n'
        )
        prefix, _ = text.split("\n[[panel.members]]", 1)
        prefix = prefix.replace(
            'synthesizer_model = "sonnet@high"',
            'synthesizer_model = "claude-opus-5-5@high"',
        ).replace(
            "gpt-6.2-sol@high",
            "gpt-6.3-sol@medium",
        )
        updated_toml = (
            prefix
            + '\n[[panel.members]]\nid = "ux_copy"\nperspective = "UX & Copy"\nprovider = "claude_sub"\nmodel = "opus@high"\n'
        )
        self.config_path.write_text(updated_toml, encoding="utf-8")
        self.server.loader.reload(force=True)
        eng = engine.OrchestrationEngine(
            self.server.repo_path,
            self.server.loader,
            self.server.store,
            credentials_path=self.credentials_path,
        )
        rid1 = eng.create_run(rfc, mode="panel")
        events1 = [e for e in self.server.store.get_events(rid1) if e["kind"] == "model_upgrade_available"]
        self.assertEqual(len(events1), 1)
        upgrades = json.loads(events1[0]["payload_json"])["upgrades"]
        self.assertEqual([u["fingerprint"] for u in upgrades], ["model-upgrade:claude_sub:claude-opus-5-5->claude-opus-5-6"])
        self.assertEqual(
            [(s["kind"], s["id"]) for s in upgrades[0]["slots"]],
            [("panelist", "panel:synthesizer")],
        )

        studio_settings.dismiss_model_upgrade(self.credentials_path, upgrades[0]["fingerprint"])
        self.server.store.update_run_status(rid1, RunStatus.COMPLETED)
        rid2 = eng.create_run(rfc, mode="panel")
        events2 = [e for e in self.server.store.get_events(rid2) if e["kind"] == "model_upgrade_available"]
        self.assertEqual(events2, [])


class UpgradeApiIntegrationTests(UpgradeApiCase):
    """HTTP workflows and permissions."""

    def test_catalog_endpoint_reachable(self):
        status, _, body = self.get("/api/models/catalog")
        self.assertEqual(status, 200)
        self.assertIn("models", body)

    def test_non_git_canvas_records_upgrade_once_on_replay(self):
        payload = {"rfc_markdown": "# Test", "lineup": self.lineup(), "launch_request_id": "upgrade-replay"}
        with patch.object(web_server._CanvasRequestHandler, "_preflight", return_value=(None, [])):
            status, _, body = self.send_json("/api/runs/start", payload)
            self.assertEqual(status, 201, body)
            self.assertEqual(self.send_json("/api/runs/start", payload)[2]["run_id"], body["run_id"])
        events = [e for e in self.server.store.get_events(body["run_id"]) if e["kind"] == "model_upgrade_available"]
        self.assertEqual(len(events), 1)
        self.assertIn(SOL, [u["fingerprint"] for u in json.loads(events[0]["payload_json"])["upgrades"]])

    def lineup(self):
        roles = {name: role.provider for name, role in self.server.loader.current.roles.items()}
        roles["bulk_worker"] = "codex_sub"
        return {"roles": roles, "model_overrides": {"bulk_worker": "codex_sub:gpt-6.2-sol@high"}}

    def selection(self):
        return {"fingerprints": [SOL], "expected_workspace": {
            "path": str(self.repo), "generation": self.server.workspace_generation,
        }}

    def query(self, **extra):
        status, _, body = self.send_json(QUERY, {"lineup": self.lineup(), **extra})
        self.assertEqual(status, 200, body)
        return body

    def test_slot_fingerprints(self):
        slot = dict(kind="role", id="a", from_spec="gpt-6.2-sol@high", to_spec="gpt-6.3-sol@medium")
        self.assertEqual(len({catalog.upgrade_fingerprint("project_role", SOL, {**slot, **change})
                              for change in ({}, {"id": "b"}, {"from_spec": "gpt-6.2-sol@low"},
                                             {"from_spec": "gpt-6.2-sol@high+fast"})}), 4)

    def test_selected_upgrade_preflight_and_retry(self):
        text = self._write_project_toml()
        table = {"backend_core": {"review": ["codex_sub:gpt-6.2-sol@high"]}}
        saved = studio_settings.save_scene_mode(self.credentials_path, "off", table)
        preview = self.query()
        slots = next(row["slots"] for row in preview["upgrades"] if row["fingerprint"] == SOL)
        self.assertEqual({s["scope"] for s in slots}, {"run_only", "project_role", "project_fallback", "device_scene"})
        self.assertEqual(len({s["slot_id"] for s in slots}), len(slots))
        self.assertTrue(all(s["original_fingerprint"] and s["from_spec"] and s["to_spec"] for s in slots))
        ids = [s["slot_id"] for s in slots if s["scope"] != "run_only"]
        request = {"expected_workspace": preview["workspace"], "selected_slot_ids": ids}
        before = self.config_path.read_bytes()
        stale = dict(preview["workspace"], generation=99999)
        self.assertEqual(self.send_json(EDIT, dict(request, expected_workspace=stale))[0], 409)
        self.assertEqual(self.config_path.read_bytes(), before)
        self.config_path.write_text(text.replace("sol@max+fast", "sol@max"), encoding="utf8")
        modified = self.config_path.read_bytes()
        self.assertEqual(self.send_json(EDIT, request)[0], 409)
        self.assertEqual(self.config_path.read_bytes(), modified)
        self.assertEqual(studio_settings.load_scene_mode(self.credentials_path), saved)
        self.config_path.write_bytes(before)
        changed_table = {"backend_core": {"review": ["codex_sub:gpt-6.2-sol@low"]}}
        studio_settings.save_scene_mode(self.credentials_path, "off", changed_table)
        self.assertEqual(self.send_json(EDIT, request)[0], 409)
        self.assertEqual(self.config_path.read_bytes(), before)
        studio_settings.save_scene_mode(self.credentials_path, "off", table)
        with patch.object(studio_settings, "save_scene_mode", side_effect=OSError("injected")):
            first = self.send_json(EDIT, request)[2]
        self.assertEqual([r["status"] for r in first["results"]],
                         ["failed" if s["scope"] == "device_scene" else "applied"
                          for s in slots if s["scope"] != "run_only"])
        import tomllib
        role = tomllib.loads(self.config_path.read_text(encoding="utf8"))["roles"]["bulk_worker"]
        self.assertEqual(role["model"], "codex_sub:gpt-6.3-sol@medium")
        self.assertEqual(role["fallback"][0]["model"], "gpt-6.3-sol@medium")
        with patch.object(web_server, "_replace_config_file", side_effect=AssertionError("duplicate edit")):
            retry = self.send_json(EDIT, request)[2]
        self.assertEqual([r["status"] for r in retry["results"]], ["applied"] * len(ids))
        updated = studio_settings.load_scene_mode(self.credentials_path)
        self.assertEqual(updated["table"]["backend_core"]["review"], ["codex_sub:gpt-6.3-sol@medium"])
        with patch.object(studio_settings, "save_scene_mode", side_effect=AssertionError("duplicate save")):
            self.assertEqual(self.send_json(EDIT, {"selected_slot_ids": ids})[2]["changed"], [])

    def test_scene_workspace(self):
        from tests.readiness_fixtures import all_ready_host
        self.enterContext(all_ready_host())
        ws = self.selection()["expected_workspace"]
        def put(**fields):
            return self.send_json("/api/scene-mode", fields, method="PUT")[0]
        self.assertEqual(put(state="off"), 200)
        self.assertEqual(put(state="on", expected_workspace=dict(ws, generation=99999)), 409)
        self.assertEqual(studio_settings.load_scene_mode(self.credentials_path)["state"], "off")
        self.assertEqual(put(state="on", expected_workspace=ws), 200)

    def test_mixed_selection_submits_only_project_fallback_transitions(self):
        self._write_project_toml()
        selected = self.query(panelists=[{"id": "ux_copy", "provider": "claude_sub",
                                          "model": "claude-opus-4-6"}])["upgrades"]
        self.assertTrue(any(u["from_model"] == "claude-opus-4-6" for u in selected))
        project = [u["fingerprint"] for u in selected if any(s["kind"] == "fallback" for s in u["slots"])]
        self.assertEqual(project, [SOL])
        request = {**self.selection(), "fingerprints": project}
        self.assertEqual(self.send_json(EDIT, request)[2], {"changed": project})
        self.assertEqual(self.send_json(EDIT, request)[0], 400)

    def test_dismiss_batch_preserves_settings_on_read_failure(self):
        from vibebaton import studio_settings
        path = studio_settings.settings_path(self.credentials_path)
        original = b'{"scene_mode": {"state":"custom"}}'
        request = {"fingerprints": [SOL, SOL.replace("6.3", "6.4")]}
        path.write_bytes(original)
        with patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            self.assertEqual(self.send_json(QUERY + "/dismiss", request)[0], 500)
        self.assertEqual(path.read_bytes(), original)
        for invalid in (b"{", b"[]"):
            path.write_bytes(invalid)
            self.assertEqual(self.send_json(QUERY + "/dismiss", request)[0], 500)
            self.assertEqual(path.read_bytes(), invalid)
        path.write_bytes(original)
        with patch.object(studio_settings, "_write", wraps=studio_settings._write) as write:
            self.assertEqual(self.send_json(QUERY + "/dismiss", request)[0], 200)
            write.assert_called_once()
        self.assertEqual(json.loads(path.read_bytes()), {**json.loads(original),
                         "dismissed_model_upgrades": request["fingerprints"]})

    def test_query_slots_prices_dismiss_and_new_target(self):
        price = {"input_per_1m": 1., "output_per_1m": 2., "cached_input_per_1m": .5}
        self.config_path.write_text(self.example_path.read_text(encoding="utf8") + "\n# project\n", encoding="utf8")
        cfg = self.server.loader.reload(force=True)
        cfg.providers["codex_sub"].model_pricing["gpt-6.2-sol"] = price
        cfg.providers["codex_sub"].model_pricing["gpt-6.3-sol"] = {}
        before = self.config_path.read_bytes()
        spec = "codex_sub:gpt-6.2-sol@high"
        body = self.query(panelists=[{"id": "ux_copy", "provider": "codex_sub", "model": "gpt-6.2-sol@low"}],
                          scenes={"backend_core": {"review": ["other:unknown", spec, spec]}})
        self.assertFalse(body["refreshing"])
        row = next(u for u in body["upgrades"] if u["fingerprint"] == SOL)
        slots = row["slots"]
        self.assertEqual({k: v for k, v in row.items() if k != "slots"}, {
            "fingerprint": SOL, "provider": "codex_sub", "from_model": "gpt-6.2-sol", "to_model": "gpt-6.3-sol",
            "from_label": "GPT-6.2 Sol", "to_label": "GPT-6.3 Sol", "availability": "provider_list",
            "price_from": price, "price_to": None,
        })
        for kind, key, source, target in (
            ("role", "bulk_worker", spec, "codex_sub:gpt-6.3-sol@medium"),
            ("panelist", "ux_copy", "gpt-6.2-sol@low", "gpt-6.3-sol@low"),
            ("fallback", "bulk_worker:1", "gpt-6.2-sol@max", "gpt-6.3-sol@medium"),
            ("scene", "backend_core:review:1", spec, "codex_sub:gpt-6.3-sol@medium"),
            ("scene", "backend_core:review:2", spec, "codex_sub:gpt-6.3-sol@medium"),
        ):
            expected = {"kind": kind, "id": key, "from_spec": source, "to_spec": target}
            self.assertIn(expected, [{k: slot[k] for k in expected} for slot in slots])
        self.assertGreater(sum(slot["kind"] == "role" for slot in slots), 1)
        self.assertEqual(self.send_json(QUERY + "/dismiss", {"fingerprints": [SOL]})[2], {"ok": True})
        self.assertNotIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
        newer = catalog._classify_remote_model("gpt-6.4-sol", {"litellm_provider": "openai"})
        self.cli_models["codex_sub"]["gpt-6.4-sol"] = ["medium"]
        self.seed_cache(models=[newer])
        self.assertIn(SOL.replace("6.3", "6.4"), [u["fingerprint"] for u in self.query()["upgrades"]])
        self.assertEqual(before, self.config_path.read_bytes())
        self.server.cli_model_probe.assert_not_called()
        self.server.pricing_fetcher.assert_not_called()

    def test_example_and_non_toml_skip_fallbacks_and_writes(self):
        for path in (self.config_path, self.repo / "config.json"):
            with self.subTest(path=path):
                if path.suffix == ".json":
                    import tomllib
                    path.write_text(json.dumps(tomllib.loads(self.example_path.read_text(encoding="utf8"))),
                                    encoding="utf8")
                    self.config_path.unlink()
                    self.server.loader = web_server.HotReloadConfig(path)
                before = path.read_bytes()
                rows = self.query()["upgrades"]
                self.assertTrue(rows)
                self.assertFalse(any(s["kind"] == "fallback" for u in rows for s in u["slots"]))
                status, _, result = self.send_json(EDIT, self.selection())
                self.assertEqual(status, 200)
                self.assertEqual(result["changed"], [])
                self.assertTrue(result["skipped"])
                self.assertEqual(path.read_bytes(), before)
                if path.suffix == ".json":
                    self.assertFalse(self.config_path.exists())

    def test_query_resolves_legacy_role_but_keeps_original_slot(self):
        self._write_project_toml()
        lineup = self.lineup()
        for model in ("opus-5.5", "claude-opus-5-5", "opus"):
            with self.subTest(model=model):
                spec = f"claude_sub:{model}@high"
                lineup["model_overrides"]["critical_executor"] = spec
                slots = [(u["fingerprint"], s["from_spec"]) for u in self.query(lineup=lineup)["upgrades"]
                         for s in u["slots"] if s["kind"] == "role" and s["id"] == "critical_executor"]
                self.assertEqual(slots, [] if model == "opus" else [(OPUS, spec)])

    def test_http_edit_explicit_roles_and_triple_quoted_fallback(self):
        import tomllib

        original = self._write_project_toml()
        for quote in ('"', '"""', "'''"):
            with self.subTest(quote=quote):
                text = original.replace("[roles.", "[roles]\n[roles.", 1) if quote == '"' else original
                text = text.replace('"gpt-6.2-sol@max+fast"', f'{quote}gpt-6.2-sol@max+fast{quote}')
                text = text.replace('fallback = [', 'fallback = [ # keep fallback\n')
                expected = tomllib.loads(text)
                expected["roles"]["micro_orchestrator"]["model"] = "gpt-6.3-sol@medium"
                role = expected["roles"]["bulk_worker"]
                role["model"] = "codex_sub:gpt-6.3-sol@medium"
                role["fallback"][0]["model"] = "gpt-6.3-sol@medium"
                self.config_path.write_text(text, encoding="utf-8")
                self.server.loader.reload(force=True)
                self.assertIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
                status, _, body = self.send_json(EDIT, self.selection())
                self.assertEqual(status, 200, body)
                updated = self.config_path.read_text(encoding="utf-8")
                self.assertIn("# keep fallback", updated)
                self.assertEqual(tomllib.loads(updated), expected)

    def test_http_edit_inline_role_table(self):
        import tomllib

        original = self._write_project_toml()
        before, _ = original.split("[roles.bulk_worker]\n")
        before = before.replace("gpt-6.2-sol@high", "gpt-6.3-sol@medium")
        _, after = original.split("[panel]\n")
        inline_toml = (
            before
            + "[roles]\n"
            + 'bulk_worker = { provider = "codex_sub", model = "gpt-6.2-sol@high", fallback = [{provider="codex_sub", model="gpt-6.2-sol@max+fast"}] } # keep inline role\n'
            + 'critical_executor = { provider = "claude_sub", model = "opus@high" }\n\n'
            + "[panel]\n"
            + after
        )
        expected = tomllib.loads(inline_toml)
        role = expected["roles"]["bulk_worker"]
        role["model"] = "gpt-6.3-sol@medium"
        role["fallback"][0]["model"] = "gpt-6.3-sol@medium"
        self.config_path.write_text(inline_toml, encoding="utf-8")
        self.server.loader.reload(force=True)
        self.assertIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
        status, _, body = self.send_json(EDIT, self.selection())
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"changed": [SOL]})
        updated = self.config_path.read_text(encoding="utf-8")
        self.assertIn("# keep inline role", updated)
        self.assertEqual(tomllib.loads(updated), expected)

    def test_http_edit_escaped_model_key_in_fallback_and_inline_role(self):
        import tomllib

        original = self._write_project_toml()
        text = original.replace('{provider="codex_sub", model="gpt-6.2-sol@max+fast"}',
                                r'{provider="codex_sub", "mod\u0065l"="gpt-6.2-sol@max+fast"}')
        expected = tomllib.loads(text)
        expected["roles"]["micro_orchestrator"]["model"] = "gpt-6.3-sol@medium"
        role = expected["roles"]["bulk_worker"]
        role["model"] = "codex_sub:gpt-6.3-sol@medium"
        role["fallback"][0]["model"] = "gpt-6.3-sol@medium"
        self.config_path.write_text(text, encoding="utf-8")
        self.server.loader.reload(force=True)
        self.assertIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
        status, _, body = self.send_json(EDIT, self.selection())
        self.assertEqual(status, 200, body)
        updated = self.config_path.read_text(encoding="utf-8")
        self.assertIn(r'"mod\u0065l"', updated)
        self.assertEqual(tomllib.loads(updated), expected)

    def test_http_edit_root_inline_roles_collection(self):
        import re
        import tomllib

        original = self._write_project_toml()
        stripped = re.sub(r"(?ms)^\[roles\.[^\]]+\]\r?\n.*?(?=^\[|\Z)", "", original)
        root_inline = (
            'roles = { micro_orchestrator = { provider = "codex_sub", model = "gpt-6.3-sol@medium" }, '
            'bulk_worker = { provider = "codex_sub", model = "gpt-6.2-sol", fallback = [{provider="codex_sub", model="gpt-6.2-sol@max"}] }, '
            'critical_executor.provider = "claude_sub", critical_executor.model = "opus@high" } # keep root roles\n'
            + stripped
        )
        expected = tomllib.loads(root_inline)
        expected["roles"]["bulk_worker"]["model"] = "gpt-6.3-sol@medium"
        expected["roles"]["bulk_worker"]["fallback"][0]["model"] = "gpt-6.3-sol@medium"
        self.config_path.write_text(root_inline, encoding="utf-8")
        self.server.loader.reload(force=True)
        self.assertIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
        status, _, body = self.send_json(EDIT, self.selection())
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"changed": [SOL]})
        updated = self.config_path.read_text(encoding="utf-8")
        self.assertIn("# keep root roles", updated)
        self.assertEqual(tomllib.loads(updated), expected)

    def test_http_edit_inline_role_with_commented_multiline_fallback(self):
        import tomllib

        original = self._write_project_toml()
        before, _ = original.split("[roles.bulk_worker]\n")
        before = before.replace("gpt-6.2-sol@high", "gpt-6.3-sol@medium")
        _, after = original.split("[panel]\n")
        inline_toml = (
            before
            + "[roles]\n"
            + 'bulk_worker = { provider = "codex_sub", fallback = [\n'
            + " # worker's backup ] \"quote\" [\n"
            + ' {provider="codex_sub", model="gpt-6.2-sol@max+fast"}\n'
            + '], model = "gpt-6.2-sol@high" }\n'
            + 'critical_executor = { provider = "claude_sub", model = "opus@high" }\n\n'
            + "[panel]\n"
            + after
        )
        expected = tomllib.loads(inline_toml)
        expected["roles"]["bulk_worker"]["model"] = "gpt-6.3-sol@medium"
        expected["roles"]["bulk_worker"]["fallback"][0]["model"] = "gpt-6.3-sol@medium"
        self.config_path.write_text(inline_toml, encoding="utf-8")
        self.server.loader.reload(force=True)
        self.assertIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
        status, _, body = self.send_json(EDIT, self.selection())
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"changed": [SOL]})
        updated = self.config_path.read_text(encoding="utf-8")
        self.assertIn("# worker's backup ] \"quote\" [", updated)
        self.assertEqual(tomllib.loads(updated), expected)

    def test_http_edit_dotted_role_keys(self):
        import tomllib

        original = self._write_project_toml()
        before, rest = original.split("[roles.bulk_worker]\n")
        fields, after = rest.split("[roles.critical_executor]")
        expected = tomllib.loads(original)
        for header, prefix in (("[roles]\n", "bulk_worker."), ("", "roles.bulk_worker."),
                               ("", 'roles . "bulk_worker" . ')):
            with self.subTest(prefix=prefix):
                dotted = "".join(f"{prefix}{line} # keep\n" for line in fields.splitlines())
                text = header + dotted + before + "[roles.critical_executor]" + after
                self.assertEqual(tomllib.loads(text), expected)
                self.config_path.write_text(text, encoding="utf-8")
                self.server.loader.reload(force=True)
                self.assertIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
                status, _, body = self.send_json(EDIT, self.selection())
                self.assertEqual(status, 200, body)
                self.assertEqual(body, {"changed": [SOL]})
                updated = self.config_path.read_text(encoding="utf-8")
                self.assertEqual(updated, text.replace("gpt-6.2-sol@high", "gpt-6.3-sol@medium")
                                 .replace("gpt-6.2-sol@max+fast", "gpt-6.3-sol@medium"))

    def test_http_edit_multiline_triple_quoted_primary_models(self):
        import tomllib

        original = self._write_project_toml()
        for quote, comment in (('"""', "# keep basic"), ("'''", "# keep literal")):
            with self.subTest(quote=quote):
                text = original.replace(
                    'model = "codex_sub:gpt-6.2-sol@high"',
                    f'model = {quote}\ncodex_sub:gpt-6.2-sol@high{quote} {comment}',
                )
                expected = tomllib.loads(text)
                expected["roles"]["micro_orchestrator"]["model"] = "gpt-6.3-sol@medium"
                role = expected["roles"]["bulk_worker"]
                role["model"] = "codex_sub:gpt-6.3-sol@medium"
                role["fallback"][0]["model"] = "gpt-6.3-sol@medium"
                self.config_path.write_text(text, encoding="utf-8")
                self.server.loader.reload(force=True)
                self.assertIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
                status, _, body = self.send_json(EDIT, self.selection())
                self.assertEqual(status, 200, body)
                self.assertEqual(body, {"changed": [SOL]})
                updated = self.config_path.read_text(encoding="utf-8")
                self.assertIn(comment, updated)
                self.assertEqual(tomllib.loads(updated), expected)

    def test_http_edit_guards_and_atomic_failure(self):
        self._write_project_toml()
        before = self.config_path.read_bytes()
        selection = self.selection()
        status, _, error = self.send_json(EDIT, {**selection, "expected_workspace": {"path": "other", "generation": 1}})
        self.assertEqual((status, error["code"]), (409, "WORKSPACE_CHANGED"))
        self.assertEqual(self.send_json(EDIT, {"fingerprints": [SOL]})[0], 400)
        with patch.object(Path, "replace", side_effect=OSError("injected")):
            self.assertEqual(self.send_json(EDIT, selection)[0], 500)
        self.assertEqual(self.config_path.read_bytes(), before)
        self.assertEqual(self.send_json(EDIT, selection)[2], {"changed": [SOL]})
        updated = self.config_path.read_bytes()
        self.assertNotEqual(updated, before)
        self.assertEqual(self.send_json(EDIT, selection)[0], 400)
        self.assertEqual(self.config_path.read_bytes(), updated)
        table = before.decode("utf8").replace('fallback = [{provider="codex_sub", model="gpt-6.2-sol@max+fast"}, {provider="claude_sub", model="sonnet@medium"}]',
                                 '[[roles.bulk_worker.fallback]]\nprovider = "codex_sub"\nmodel = "gpt-6.2-sol"')
        self.config_path.write_text(table, encoding="utf8")
        before = self.config_path.read_bytes()
        self.assertEqual(self.send_json(EDIT, selection)[0], 400)
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_validation_and_permissions(self):
        lineup = self.lineup()
        for bad in ({"lineup": {"roles": {}, "model_overrides": {}}},
                    {"lineup": {**lineup, "model_overrides": {"bulk_worker": "other:foo"}}},
                    {"lineup": lineup, "scenes": {"unknown": {}}},
                    {"lineup": lineup, "panelists": [{"id": "a", "provider": "one", "model": "two:m"}]}):
            self.assertEqual(self.send_json(QUERY, bad)[0], 400)
        self.assertEqual(self.send_json(QUERY + "/dismiss", {"fingerprints": [SOL, None]})[0], 400)
        self.assertIn(SOL, [u["fingerprint"] for u in self.query()["upgrades"]])
        with patch.object(web_server._CanvasRequestHandler, "_is_trusted_local_request", return_value=False):
            for route, payload in ((QUERY, {"lineup": lineup}), (QUERY + "/dismiss", {"fingerprints": [SOL]}),
                                   (EDIT, self.selection()), (SYNC, {"background": True})):
                self.assertEqual(self.send_json(route, payload)[0], 200, route)
                with patch.object(self, "DEV_ORIGIN", "https://untrusted.invalid"):
                    self.assertEqual(self.send_json(route, payload)[0], 403, route)

    def test_canvas_presets_only(self):
        presets = web_server.presets
        with patch.object(presets, "load_preset", wraps=presets.load_preset) as load:
            preset = self.get("/api/presets")[2]["presets"][0]["id"]
            self.assertEqual(self.get("/api/presets/" + preset)[0], 200)
            self.assertGreaterEqual(load.call_count, 2)
            for call in load.call_args_list:
                self.assertIn("gpt-6.3-sol", [m["id"] for m in call.kwargs["models"]])
            status, _, _ = self.send_json("/api/graph/simulate", {
                "preset_id": preset, "scenario": next(iter(web_server.SCENARIOS)),
            })
            self.assertEqual(status, 200)
            self.assertNotIn("models", load.call_args.kwargs)

    def test_four_refresh_entries(self):
        self.assertEqual(self.send_json(SYNC, {"background": True})[2], {"ok": True, "started": False})
        self.assertEqual(self.send_json(SYNC, {"background": 1})[0], 400)
        os.environ["VIBEBATON_DISABLE_MODEL_SYNC"] = "0"
        self.seed_cache(fetched_at=time.time())
        self.enterContext(patch.object(web_server, "_run_cli_registry_scan", return_value=(200, {})))
        active = peak = 0
        lock = threading.Lock()

        def probe():
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                return self.blocked_probe()
            finally:
                with lock:
                    active -= 1

        self.server.cli_model_probe.side_effect = probe
        scan = "/api/cli-registry/scan"
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(self.send_json(SYNC, {"background": True})[2], {"ok": True, "started": True})
            try:
                self.assertTrue(self.entered.wait(3))
                daily = catalog.start_daily_sync(
                    cache_path=self.cache, stop_event=threading.Event(), wait_fn=lambda *_: True,
                    cli_probe=self.server.cli_model_probe, speed_probe=self.server.cli_speed_probe,
                    declared_probe=self.server.cli_declared_probe, vendor_probe=self.server.vendor_model_probe,
                    fetcher=self.server.pricing_fetcher,
                )
                foreground = pool.submit(self.send_json, SYNC, {})
                self.assertFalse(self.send_json(SYNC, {"background": True})[2]["started"])
                self.assertEqual(self.send_json(scan, {"force": True})[0], 200)
                self.assertTrue(self.get("/api/models/catalog")[2]["cache"]["refreshing"])
                self.assertTrue(self.query()["refreshing"])
                self.assertTrue(daily.is_alive())
                self.assertFalse(foreground.done())
                self.server.cli_model_probe.assert_called_once()
            finally:
                self.release.set()
            daily.join(5)
            self.assertFalse(daily.is_alive())
            status, _, result = foreground.result(5)
            self.assertEqual(status, 200)
            self.assertTrue(result["skipped_fresh"])
            self.assertIn("catalog", result)
        self.assertFalse(self.get("/api/models/catalog")[2]["cache"]["refreshing"])
        self.assertFalse(self.query()["refreshing"])
        self.assertFalse(self.send_json(SYNC, {"background": True})[2]["started"])
        self.assertEqual(self.send_json(scan, {"force": True})[0], 200)
        self.assertEqual((self.server.cli_model_probe.call_count, peak), (4, 1))
        self.server.pricing_fetcher.assert_not_called()


if __name__ == "__main__":
    unittest.main()
