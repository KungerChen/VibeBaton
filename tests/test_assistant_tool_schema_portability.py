import unittest

from vibebaton.assistant_tools import REGISTRY


class ToolSchemaPortabilityTests(unittest.TestCase):
    def test_no_tool_input_schema_combines_alternatives_at_the_top_level(self) -> None:
        # Claude's API (also through its OpenAI-compatible endpoint) rejects the whole request when any
        # tool's input schema has oneOf, anyOf or allOf at the top level. Validators enforce such choices.
        for name, tool in REGISTRY.items():
            with self.subTest(tool=name):
                self.assertEqual(tool.parameters.get("type"), "object")
                self.assertFalse({"oneOf", "anyOf", "allOf"} & tool.parameters.keys())


if __name__ == "__main__":
    unittest.main()
