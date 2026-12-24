"""命令行和 MCP 发车时，评审职责分离按已同步的目录和就绪渠道决定是否执行。"""

import io
import json
import os
import tempfile
import threading
import tomllib
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from tests.approval_policy_fixtures import make_repo_with_policy
from tests.readiness_fixtures import all_ready_host, make_readiness_snapshot
from tests.repair_fixtures import legacy_sample
from vibebaton import cli, mcp_server, model_catalog, web_server, workflow_recommend
from vibebaton.db import StateStore
from vibebaton.schemas import RunStatus

# 比内置表更新的型号，只有同步下来的目录里才有。
OPUS, ASTRA = "claude-opus-99", "gpt-99-astra"
CONFIG = f"""
[daemon]
prevent_sleep_windows = false
[notifications]
enabled = false
[pricing]
auto_sync = false
[policies]
review_separation = "default"
[providers.claude_sub]
command = ["claude", "--model", "{{model}}"]
[providers.codex_sub]
command = ["codex", "--model", "{{model}}"]
[roles.tactical_planner]
provider = "claude_sub"
model = "{OPUS}@high"
[roles.critical_executor]
provider = "claude_sub"
model = "{OPUS}@medium"
[roles.milestone_reviewer]
provider = "claude_sub"
model = "{OPUS}@high"
fallback = [{{ provider = "codex_sub", model = "{ASTRA}@high" }}]
"""


class ReviewSeparationLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                                     VIBEBATON_DISABLE_MODEL_SYNC="1", HOME=str(self.tmp), USERPROFILE=str(self.tmp)))
        self.enterContext(all_ready_host())
        self.catalog = self.tmp / ".vibebaton/model_catalog_cache.json"
        self.catalog.parent.mkdir()
        self.catalog.write_text(json.dumps({"models": [
            {"id": OPUS, "family": "claude", "providers": ["claude_sub"]},
            {"id": ASTRA, "family": "openai", "providers": ["codex_sub"]},
        ]}), encoding="utf-8")

    def sign_out(self, provider: str, module=workflow_recommend) -> None:
        build = module.build_readiness_snapshot

        def without_login(repo, cfg, *args, **kwargs):
            return replace(build(repo, cfg, *args, **kwargs),
                           providers=make_readiness_snapshot(cfg, not_ready={provider}).providers)

        self.enterContext(patch.object(module, "build_readiness_snapshot", without_login))

    def make_repo(self, name: str, config: str = CONFIG) -> Path:
        self.repo = make_repo_with_policy(self.tmp / name, None)
        self.configure(config)
        return self.repo

    def configure(self, text: str) -> None:
        (self.repo / ".baton/baton.toml").write_text(text, encoding="utf-8")

    def launch(self, entry: str, *args: str, config: str = CONFIG):
        """返回冻结的策略、启用快照和给用户的提示。"""
        repo = self.make_repo(entry, config)
        if entry == "cli":
            with (patch.object(cli, "_spawn_detached_daemon", return_value=42), redirect_stdout(io.StringIO()),
                  redirect_stderr(io.StringIO()) as err):
                self.assertEqual(cli.main(["run", "--repo", str(repo), "--rfc", ".baton/00_RFC.md", "--detach", *args]), 0,
                                 err.getvalue())
            notice = err.getvalue()
        else:
            with patch.object(mcp_server, "_spawn_detached_daemon", return_value=42):
                reply = mcp_server.VibeBatonMCPServer(repo).handle_request({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "baton_start", "arguments": {"rfc_path": ".baton/00_RFC.md"}},
                })
            self.assertFalse(reply["result"]["isError"], reply)
            notice = json.dumps(json.loads(reply["result"]["content"][0]["text"]).get("warnings", ""))
        store = StateStore(repo / ".baton/state.sqlite", workspace=repo)
        return *store.load_review_separation_snapshot(store.get_latest_run()["id"]), notice

    def revise_in_studio(self):
        """在 Studio 对刚发起的运行「要求修改」，返回子运行冻结的策略和启用快照。"""
        store = StateStore(self.repo / ".baton/state.sqlite", workspace=self.repo)
        parent = store.get_latest_run()
        store.set_run_result_sha(parent["id"], parent["start_sha"])
        legacy_sample(store, parent["id"])
        store.update_run_status(parent["id"], RunStatus.READY_FOR_FINAL_GATE)
        reply = self.ask_studio(f"/api/runs/{parent['id']}/request-changes", {"note": "Shorter."})
        return store.load_review_separation_snapshot(reply["revision_run_id"])

    def ask_studio(self, path: str, body: dict) -> dict:
        server = web_server.create_server(
            self.repo, port=0, daemon_spawner=lambda *args: 43, credentials_path=self.catalog.with_name("credentials.json"),
            assistant_config_path=self.tmp / "assistant.json")
        self.addCleanup(server.server_close)
        threading.Thread(target=server.handle_request, daemon=True).start()
        if "expected_workspace" in body:
            body = {**body, "expected_workspace": {"path": str(self.repo), "generation": server.workspace_generation}}
        with closing(HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)) as conn:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            return json.loads(conn.getresponse().read())

    def test_models_newer_than_the_bundled_table_count(self) -> None:
        self.assertFalse({OPUS, ASTRA} & {entry["id"] for entry in model_catalog.BUNDLED_MODELS})
        for entry in ("cli", "mcp"):
            with self.subTest(entry=entry):
                policy, snapshot, notice = self.launch(entry)
                self.assertEqual((policy, snapshot.excluded), ("default", {}))
                self.assertTrue(snapshot.active)
                self.assertEqual(snapshot.review_models, {OPUS, ASTRA})
                self.assertNotIn("review_separation", notice)

    def test_reviewer_without_login_does_not_count_and_is_reported(self) -> None:
        self.sign_out("codex_sub")
        for entry in ("cli", "mcp"):
            with self.subTest(entry=entry):
                policy, snapshot, notice = self.launch(entry)
                self.assertEqual((policy, snapshot.active), ("default", False))
                self.assertEqual(snapshot.excluded, {f"codex_sub:{ASTRA}@high": "provider_not_ready"})
                self.assertIn("review_separation_inactive", notice)
                self.assertIn(f"not ready at launch (not installed, not signed in or missing its key): codex_sub:{ASTRA}@high",
                              notice)

    def test_unknown_models_are_reported(self) -> None:
        self.catalog.unlink()
        for entry in ("cli", "mcp"):
            with self.subTest(entry=entry):
                _, snapshot, notice = self.launch(entry)
                self.assertFalse(snapshot.active)
                self.assertIn("review_separation_inactive", notice)
                self.assertIn(f"claude_sub:{OPUS}@high", notice)

    def test_preview_flags_a_reviewer_only_when_no_other_may_stand_in(self) -> None:
        """逐个假设最后写代码的模型。备用评审接得上的，发车页不算冲突。"""
        alone = "\n".join(line for line in CONFIG.splitlines() if not line.startswith("fallback"))
        both = CONFIG.replace("[roles.milestone_reviewer]", f'fallback = [{{ provider = "codex_sub", model = "{ASTRA}@medium" }}]\n'
                                                            "[roles.milestone_reviewer]")
        second = f'''
[roles.micro_orchestrator]
provider = "codex_sub"
model = "{ASTRA}@high"
'''
        # The engine sends no review to such a command, which is how OpenCode is set up.
        refused = CONFIG.replace('["codex"', '["codex", "{opencode_model}"')
        for name, policy, config, conflicts in (("backup", "default", CONFIG, []), ("writers", "default", both, []),
                                                ("refused backup", "default", refused + second, ["milestone_reviewer"]),
                                                ("alone", "default", alone + second, ["milestone_reviewer"]),
                                                ("unknown backup", "default", CONFIG.replace(f"{ASTRA}@high", "no-such-model") + second,
                                                 ["milestone_reviewer"]), ("strict", "strict", CONFIG, []), ("strict writers", "strict", both, ["milestone_reviewer"])):
            with self.subTest(name):
                roles = self.make_repo(name, config) and tomllib.loads(config)["roles"]
                reply = self.ask_studio("/api/runs/review-preview", {"review_separation": policy, "expected_workspace": None, "lineup": {
                    "roles": {role: entry["provider"] for role, entry in roles.items()},
                    "model_overrides": {role: f"{entry['provider']}:{entry['model']}" for role, entry in roles.items()}}})
                self.assertTrue(reply["active"], reply)
                self.assertEqual([conflict["node_id"] for conflict in reply["conflicts"]], conflicts)
                self.assertFalse([conflict for conflict in reply["conflicts"] if conflict["suggestions"]])  # no writer is offered

    def test_unreadable_rule_state_stops_the_launch(self) -> None:
        for entry in ("cli", "mcp"):
            with (self.subTest(entry=entry), patch.object(cli, "_spawn_detached_daemon") as from_cli,
                  patch.object(mcp_server, "_spawn_detached_daemon") as from_mcp,
                  patch.object(StateStore, "load_review_separation_snapshot", side_effect=ValueError("bad row"))):
                repo = self.make_repo(entry)
                if entry == "cli":
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        self.assertEqual(
                            cli.main(["run", "--repo", str(repo), "--rfc", ".baton/00_RFC.md", "--detach"]), 1)
                else:
                    with self.assertRaisesRegex(ValueError, "bad row"):
                        mcp_server.VibeBatonMCPServer(repo).dispatch_tool(
                            "baton_start", {"rfc_path": ".baton/00_RFC.md"})
                from_cli.assert_not_called()
                from_mcp.assert_not_called()
                self.assertEqual(StateStore(repo / ".baton/state.sqlite").get_latest_run()["status"], "FAILED")

    def test_revision_checks_again_a_rule_the_parent_run_had_off(self) -> None:
        with self.subTest("in force: kept as frozen"):
            _, parent, _ = self.launch("mcp")
            self.sign_out("codex_sub", web_server)
            self.assertEqual(self.revise_in_studio(), ("default", parent))
        self.sign_out("codex_sub")
        with self.subTest("off, reviewer still signed out"):
            _, parent, _ = self.launch("cli")
            self.assertFalse(parent.active)
            self.assertEqual(self.revise_in_studio(), ("default", parent))
        with (self.subTest("off, reviewer signed in since"), all_ready_host()):
            policy, snapshot = self.revise_in_studio()
            self.assertEqual((policy, snapshot.active, snapshot.review_models), ("default", True, {OPUS, ASTRA}))

    def test_revision_checks_with_the_models_and_lock_of_its_parent_run(self) -> None:
        with self.subTest("model chosen for the run"):
            _, parent, _ = self.launch("cli", "--override", f"milestone_reviewer=codex_sub:{ASTRA}@high")
            self.assertEqual((parent.active, parent.review_models), (False, {ASTRA}))
            self.assertEqual(self.revise_in_studio(), ("default", parent))
        with self.subTest("lock lifted in the settings since"):
            metered = CONFIG.replace("[providers.codex_sub]", '[providers.codex_sub]\nbilling_kind = "metered"')
            _, parent, _ = self.launch(
                "mcp", config=metered.replace("[policies]", "[policies]\nsubscription_only = true"))
            self.assertEqual(parent.excluded, {f"codex_sub:{ASTRA}@high": "blocked_by_subscription_lock"})
            self.configure(metered)
            self.assertEqual(self.revise_in_studio(), ("default", parent))


if __name__ == "__main__":
    unittest.main()
