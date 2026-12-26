"""review_separation 配置模板、旧项目兼容与非法值校验。"""

import tempfile
import unittest
from pathlib import Path

from vibebaton.config import load_config, parse_config_dict

EXAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "baton.example.toml"


class ReviewSeparationConfigTests(unittest.TestCase):
    def test_example_template_sets_default(self):
        self.assertEqual(load_config(EXAMPLE_CONFIG).policies.review_separation, "default")

    def test_legacy_project_config_without_key_is_relaxed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baton.toml"
            path.write_text('[policies]\nbudget_profile = "eco"\n', encoding="utf-8")
            cfg = load_config(path)
        self.assertEqual(cfg.policies.budget_profile, "eco")
        self.assertEqual(cfg.policies.review_separation, "relaxed")

    def test_invalid_value_is_rejected(self):
        with self.assertRaises(ValueError) as error:
            parse_config_dict({"policies": {"review_separation": "loose"}})
        self.assertIn("review_separation", str(error.exception))

    def test_all_valid_values_load(self):
        for value in ("relaxed", "default", "strict"):
            with self.subTest(value=value):
                self.assertEqual(
                    parse_config_dict({"policies": {"review_separation": value}}).policies.review_separation,
                    value,
                )


if __name__ == "__main__":
    unittest.main()
