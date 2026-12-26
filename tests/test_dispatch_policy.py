import unittest

from vibebaton.config import PolicySettings, parse_config_dict
from vibebaton.dispatch_policy import (
    describe_filtered,
    filter_dispatch_candidates,
    is_confirmed_subscription_provider,
    subscription_only_predicate,
)


class DispatchPolicyTests(unittest.TestCase):
    def test_provider_defaults(self):
        for provider in ("claude_sub", "codex_sub", "agy_sub", "gemini_sub", "opencode_cli", "dsh_opencode"):
            with self.subTest(provider=provider):
                self.assertTrue(is_confirmed_subscription_provider(provider))
        for provider in ("claude_http", "new_http", "dsh_deepseek", "unknown_sub", ""):
            with self.subTest(provider=provider):
                self.assertFalse(is_confirmed_subscription_provider(provider))

    def test_billing_override(self):
        allowed = subscription_only_predicate({
            "custom_http": {"billing_kind": "subscription"},
            "unknown": {"billing_kind": "subscription"},
            "codex_sub": {"billing_kind": "metered"},
            "agy_sub": {"billing_kind": "invalid"},
        })
        self.assertTrue(allowed("custom_http", "a"))
        self.assertTrue(allowed("unknown", "b"))
        self.assertFalse(allowed("codex_sub", "c"))
        self.assertTrue(allowed("agy_sub", "d"))

    def test_provider_config_dataclass_compatibility(self):
        cfg = parse_config_dict({
            "providers": {
                "openai_http": {"type": "http", "base_url": "https://example.invalid/v1"},
                "custom_http": {
                    "type": "http", "base_url": "https://example.invalid/v1", "billing_kind": "subscription",
                },
                "claude_sub": {"command": ["claude", "-p", "{prompt}"]},
                "codex_sub": {"command": ["codex", "exec", "-"], "billing_kind": "metered"},
            },
        })
        self.assertFalse(is_confirmed_subscription_provider("openai_http", cfg.providers["openai_http"]))
        self.assertTrue(is_confirmed_subscription_provider("custom_http", cfg.providers["custom_http"]))
        self.assertTrue(is_confirmed_subscription_provider("claude_sub", cfg.providers["claude_sub"]))
        self.assertFalse(is_confirmed_subscription_provider("codex_sub", cfg.providers["codex_sub"]))

    def test_lock_before_predicate_and_event_attribution(self):
        candidates = [
            ("codex_sub", "a"), ("custom_http", "b"), ("agy_sub", "c"),
            ("dsh_deepseek", "d"), ("claude_sub", "e"), ("agy_sub", "c"),
        ]
        seen = []

        def eligible(provider: str, model: str) -> bool:
            seen.append((provider, model))
            return model != "b"

        kept = filter_dispatch_candidates(
            candidates, subscription_only=True,
            providers_cfg={
                "codex_sub": {"billing_kind": "metered"},
                "custom_http": {"billing_kind": "subscription"},
            },
            candidate_predicate=eligible,
        )
        self.assertEqual(kept, [("agy_sub", "c"), ("claude_sub", "e"), ("agy_sub", "c")])
        self.assertEqual(describe_filtered(candidates, kept), {
            "kept": ["agy_sub:c", "claude_sub:e", "agy_sub:c"],
            "blocked_by_subscription_lock": ["codex_sub:a", "dsh_deepseek:d"],
            "blocked_by_predicate": ["custom_http:b"],
        })
        self.assertEqual(seen, [("custom_http", "b"), *kept])

    def test_empty_and_lock_only(self):
        paid = ("new_http", "a")
        free = ("agy_sub", "b")
        for candidates, expected in [([], []), ([paid], []), ([paid, free], [free])]:
            self.assertEqual(filter_dispatch_candidates(
                candidates, subscription_only=True, providers_cfg={},
            ), expected)
        self.assertEqual(filter_dispatch_candidates(
            [paid, free], subscription_only=False, providers_cfg={},
        ), [paid, free])

    def test_predicate_failure_with_lock_disabled(self):
        def eligible(provider: str, model: str) -> bool:
            if model == "a":
                raise ValueError(model)
            return True

        candidates = [("new_http", "a"), ("new_http", "b")]
        kept = filter_dispatch_candidates(
            candidates, subscription_only=False, providers_cfg={}, candidate_predicate=eligible,
        )
        self.assertEqual(kept, [("new_http", "b")])
        self.assertEqual(describe_filtered(candidates, kept)["blocked_by_predicate"], ["new_http:a"])

    def test_policy_config(self):
        with self.assertRaisesRegex(ValueError, "billing_kind"):
            parse_config_dict({"providers": {"codex_sub": {"billing_kind": "unknown"}}})
        self.assertIs(PolicySettings().subscription_only, False)
        legacy = parse_config_dict({"policies": {"max_review_rejects": 3}})
        self.assertIs(legacy.policies.subscription_only, False)
        for value in (True, False):
            config = parse_config_dict({"policies": {"subscription_only": value}})
            self.assertIs(config.policies.subscription_only, value)
        with self.assertRaisesRegex(ValueError, "policies.subscription_only"):
            parse_config_dict({"policies": {"subscription_only": "false"}})
