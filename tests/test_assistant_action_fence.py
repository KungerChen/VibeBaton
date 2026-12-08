"""Tests for the streamed vibebaton-action fence stripper."""

from __future__ import annotations

import unittest

from vibebaton.assistant_action_fence import (
    ACTION_FENCE_INFO,
    FenceStripper,
    light_notice,
)

ACTION_FENCE = f"```{ACTION_FENCE_INFO}"


def drain(chunks: list[str]) -> tuple[FenceStripper, list[str]]:
    stripper = FenceStripper()
    deltas = [stripper.feed(chunk) for chunk in chunks]
    deltas.append(stripper.flush())
    return stripper, deltas


def chunks_at(text: str, cuts: tuple[int, ...]) -> list[str]:
    points = (0, *cuts, len(text))
    return [text[start:end] for start, end in zip(points, points[1:])]


class FenceStripperTests(unittest.TestCase):
    def test_no_chunk_split_emits_any_part_of_an_action_fence(self) -> None:
        action = '{"action": "set_budget_profile", "params": {"profile": "eco"}}'
        boundary = '{"boundary": "BOUNDARY_CREDENTIALS"}'
        open_view = '{"open_view": "#/settings/providers"}'
        text = (
            "Intro.\n"
            f"{ACTION_FENCE}\n{action}\n```\n"
            "Between.\n"
            f"{ACTION_FENCE}\n{boundary}\n```\n"
            "After.\n"
            f"{ACTION_FENCE}\n{open_view}\n```\n"
            "Not a proposal.\n"
            f'{ACTION_FENCE}\n{{"unexpected": true}}\n```\n'
            "```python\nprint('plain')\n```\n"
            "Done.\n"
        )
        expected = (
            "Intro.\nBetween.\nAfter.\nNot a proposal.\n"
            "```python\nprint('plain')\n```\nDone.\n"
        )
        expected_blocks = [
            {"action": "set_budget_profile", "params": {"profile": "eco"}},
            {"boundary": "BOUNDARY_CREDENTIALS"},
            {"open_view": "#/settings/providers"},
        ]
        hidden = (ACTION_FENCE, action, boundary, open_view, '"unexpected"')

        for cut in range(len(text) + 1):
            with self.subTest(cut=cut):
                stripper, deltas = drain([text[:cut], text[cut:]])
                self.assertEqual("".join(deltas), expected)
                for delta in deltas:
                    for fragment in hidden:
                        self.assertNotIn(fragment, delta)
                self.assertEqual(stripper.blocks(), expected_blocks)
                self.assertEqual(stripper.malformed, 1)

        with self.subTest(chunks="one-character"):
            stripper, deltas = drain([text[index:index + 1] for index in range(len(text))])
            self.assertEqual("".join(deltas), expected)
            self.assertEqual(stripper.blocks(), expected_blocks)
            self.assertEqual(stripper.malformed, 1)

    def test_three_valid_shapes_are_recorded(self) -> None:
        text = (
            f"{ACTION_FENCE}\n"
            '{"action": "set_role_model", "params": {"role": "builder", "model": "x", "provider": {"nested": 1}}}\n'
            "```\n"
            f"{ACTION_FENCE}\n"
            '{"boundary": "BOUNDARY_CREDENTIALS"}\n'
            "```\n"
            f"{ACTION_FENCE}\n"
            '{"open_view": "#/settings/providers"}\n'
            "```\n"
        )

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), "")
        self.assertEqual(stripper.blocks(), [
            {"action": "set_role_model", "params": {
                "role": "builder", "model": "x", "provider": {"nested": 1},
            }},
            {"boundary": "BOUNDARY_CREDENTIALS"},
            {"open_view": "#/settings/providers"},
        ])
        self.assertEqual(stripper.malformed, 0)

    def test_malformed_json_and_shapes_are_counted_and_dropped(self) -> None:
        payloads = [
            "{not json}",
            "[]",
            '"plain string"',
            '{"action": "set_budget_profile"}',
            '{"action": 3, "params": {}}',
            '{"boundary": 3}',
            '{"summary": "no shape"}',
            '{"action": "init_git", "params": {}, "boundary": "BOUNDARY_CREDENTIALS"}',
        ]
        text = "Before.\n" + "".join(
            f"{ACTION_FENCE}\n{payload}\n```\n" for payload in payloads
        ) + "After.\n"

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), "Before.\nAfter.\n")
        self.assertEqual(stripper.blocks(), [])
        self.assertEqual(stripper.malformed, len(payloads))

    def test_descriptive_top_level_keys_are_dropped(self) -> None:
        payloads = [
            '{"action": "init_git", "params": {}, "summary": "ignored"}',
            '{"boundary": "BOUNDARY_CREDENTIALS", "reason": "ignored"}',
            '{"open_view": "#/settings/providers", "label": "ignored"}',
        ]
        text = "".join(f"{ACTION_FENCE}\n{payload}\n```\n" for payload in payloads)

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), "")
        self.assertEqual(stripper.blocks(), [
            {"action": "init_git", "params": {}},
            {"boundary": "BOUNDARY_CREDENTIALS"},
            {"open_view": "#/settings/providers"},
        ])
        self.assertEqual(stripper.malformed, 0)

    def test_open_view_in_a_fence_requires_a_route_string(self) -> None:
        payloads = (
            '{"location": "page.blueprint"}',
            '{"open_view": {"location": "page.blueprint", "params": {}}}',
        )
        text = "".join(f"{ACTION_FENCE}\n{payload}\n```\n" for payload in payloads)
        stripper, deltas = drain([text])
        self.assertEqual("".join(deltas), "")
        self.assertEqual(stripper.blocks(), [])
        self.assertEqual(stripper.malformed, len(payloads))

    def test_unterminated_fence_is_malformed_and_withholds_everything(self) -> None:
        for finish in ("", "\n", "\nstill inside"):
            with self.subTest(finish=repr(finish)):
                text = "Before.\n" + ACTION_FENCE + '\n{"action": "set_budget_profile", "params": {}}' + finish
                stripper, deltas = drain([text])
                self.assertEqual("".join(deltas), "Before.\n")
                self.assertEqual(stripper.blocks(), [])
                self.assertEqual(stripper.malformed, 1)

        stripper = FenceStripper()
        self.assertEqual(stripper.feed(ACTION_FENCE), "")
        self.assertEqual(stripper.flush(), "")
        self.assertEqual(stripper.malformed, 1)

    def test_closing_fence_without_a_final_newline_is_parsed(self) -> None:
        text = ACTION_FENCE + '\n{"action": "init_git", "params": {}}\n```'

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), "")
        self.assertEqual(stripper.blocks(), [{"action": "init_git", "params": {}}])
        self.assertEqual(stripper.malformed, 0)

    def test_flush_finalizes_the_stream_before_the_next_feed(self) -> None:
        stripper = FenceStripper()

        self.assertEqual(stripper.feed(ACTION_FENCE), "")
        self.assertEqual(stripper.flush(), "")
        self.assertEqual(stripper.malformed, 1)

        self.assertEqual(stripper.feed("A new stream.\n"), "A new stream.\n")
        self.assertEqual(stripper.flush(), "")
        self.assertEqual(stripper.malformed, 1)

    def test_unterminated_plain_fence_still_passes_through(self) -> None:
        text = "Before.\n```python\nprint('still open')\n"

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), text)
        self.assertEqual(stripper.blocks(), [])
        self.assertEqual(stripper.malformed, 0)

    def test_plain_code_blocks_pass_through_byte_for_byte(self) -> None:
        text = (
            "Before\r\n"
            "```python\r\nprint('a ``` b')\r\n```\r\n"
            "```\r\nno language\r\n```\r\n"
            "```vibebaton-action-example\r\nnot a proposal\r\n```\r\n"
            "After\r\n"
        )
        for cut in range(len(text) + 1):
            with self.subTest(cut=cut):
                stripper, deltas = drain([text[:cut], text[cut:]])
                self.assertEqual("".join(deltas), text)
                self.assertEqual(stripper.blocks(), [])
                self.assertEqual(stripper.malformed, 0)

    def test_crlf_and_backticks_inside_json_strings(self) -> None:
        payload = (
            '{"action": "set_role_model", "params": '
            '{"role": "builder", "model": "provider```model"}}'
        )
        text = "Intro.\r\n" + ACTION_FENCE + "\r\n" + payload + "\r\n```\r\nAfter.\r\n"

        stripper, deltas = drain(chunks_at(text, (5, 9, 27, 40)))

        self.assertEqual("".join(deltas), "Intro.\r\nAfter.\r\n")
        self.assertEqual(stripper.blocks(), [
            {"action": "set_role_model", "params": {
                "role": "builder", "model": "provider```model",
            }},
        ])
        self.assertEqual(stripper.malformed, 0)

    def test_inline_code_with_trailing_backticks_does_not_open_a_fence(self) -> None:
        action = '{"action": "init_git", "params": {}}'
        text = f"```example```\n{ACTION_FENCE}\n{action}\n```\nAfter.\n"
        expected = "```example```\nAfter.\n"

        for cut in range(len(text) + 1):
            with self.subTest(cut=cut):
                stripper, deltas = drain([text[:cut], text[cut:]])
                self.assertEqual("".join(deltas), expected)
                self.assertNotIn(action, "".join(deltas))
                self.assertEqual(stripper.blocks(), [{"action": "init_git", "params": {}}])
                self.assertEqual(stripper.malformed, 0)

    def test_tilde_fence_example_with_an_action_block_passes_through(self) -> None:
        example = (
            f"```{ACTION_FENCE_INFO}\n"
            '{"action": "init_git", "params": {}}\n'
            "```"
        )
        text = f"~~~~markdown\n{example}\n~~~~\nAfter.\n"

        for cut in range(len(text) + 1):
            with self.subTest(cut=cut):
                stripper, deltas = drain([text[:cut], text[cut:]])
                self.assertEqual("".join(deltas), text)
                self.assertEqual(stripper.blocks(), [])
                self.assertEqual(stripper.malformed, 0)

    def test_action_fence_after_a_closed_plain_fence_is_still_parsed(self) -> None:
        action = '{"boundary": "BOUNDARY_CREDENTIALS"}'
        text = (
            "~~~markdown\nnot a proposal\n~~~\n"
            f"{ACTION_FENCE}\n{action}\n```\n"
            "After.\n"
        )
        expected = "~~~markdown\nnot a proposal\n~~~\nAfter.\n"

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), expected)
        self.assertEqual(stripper.blocks(), [{"boundary": "BOUNDARY_CREDENTIALS"}])
        self.assertEqual(stripper.malformed, 0)

    def test_tilde_and_longer_backtick_action_fences_are_parsed(self) -> None:
        boundary = '{"boundary": "BOUNDARY_CREDENTIALS"}'
        open_view = '{"open_view": "#/settings/providers"}'
        text = (
            f"~~~{ACTION_FENCE_INFO}\n{boundary}\n~~~\n"
            f"````{ACTION_FENCE_INFO}\n{open_view}\n````\n"
            "After.\n"
        )

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), "After.\n")
        self.assertEqual(stripper.blocks(), [
            {"boundary": "BOUNDARY_CREDENTIALS"},
            {"open_view": "#/settings/providers"},
        ])
        self.assertEqual(stripper.malformed, 0)

    def test_lone_cr_line_endings_parse_an_action_block(self) -> None:
        payload = '{"boundary": "BOUNDARY_CREDENTIALS"}'
        text = f"Before.\r{ACTION_FENCE}\r{payload}\r```\rAfter.\r"

        for cut in range(len(text) + 1):
            with self.subTest(cut=cut):
                stripper, deltas = drain([text[:cut], text[cut:]])
                self.assertEqual("".join(deltas), "Before.\rAfter.\r")
                self.assertEqual(stripper.blocks(), [
                    {"boundary": "BOUNDARY_CREDENTIALS"},
                ])
                self.assertEqual(stripper.malformed, 0)

    def test_crlf_split_between_cr_and_lf_still_hides_the_fence(self) -> None:
        payload = '{"open_view": "#/settings/providers"}'
        text = f"Before.\r\n{ACTION_FENCE}\r\n{payload}\r\n```\r\nAfter.\r\n"

        for cut in range(len(text) + 1):
            with self.subTest(cut=cut):
                stripper, deltas = drain([text[:cut], text[cut:]])
                emitted = "".join(deltas)
                self.assertEqual(emitted, "Before.\r\nAfter.\r\n")
                for delta in deltas:
                    self.assertFalse(delta.endswith("\r"), delta)
                    self.assertFalse(delta.startswith("\r"), delta)
                for fragment in (ACTION_FENCE, payload):
                    self.assertNotIn(fragment, emitted)
                self.assertEqual(stripper.blocks(), [
                    {"open_view": "#/settings/providers"},
                ])
                self.assertEqual(stripper.malformed, 0)

    def test_non_finite_json_constants_are_malformed(self) -> None:
        payloads = [
            '{"action": "init_git", "params": {"value": NaN}}',
            '{"action": "init_git", "params": {"value": Infinity}}',
            '{"action": "init_git", "params": {"value": -Infinity}}',
        ]
        text = "Before.\n" + "".join(
            f"{ACTION_FENCE}\n{payload}\n```\n" for payload in payloads
        ) + "After.\n"

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), "Before.\nAfter.\n")
        self.assertEqual(stripper.blocks(), [])
        self.assertEqual(stripper.malformed, len(payloads))

    def test_deeply_nested_unterminated_json_does_not_break_the_stream(self) -> None:
        text = (
            "Before.\n"
            f"{ACTION_FENCE}\n"
            + "[" * 10_000
            + "\n```\nAfter.\n"
        )

        stripper, deltas = drain([text])

        self.assertEqual("".join(deltas), "Before.\nAfter.\n")
        self.assertEqual(stripper.blocks(), [])
        self.assertEqual(stripper.malformed, 1)

    def test_trailing_partial_line_waits_for_flush(self) -> None:
        stripper = FenceStripper()

        self.assertEqual(stripper.feed("Safe line.\nPlus a tail"), "Safe line.\n")
        self.assertEqual(stripper.feed(" without newline"), "")
        self.assertEqual(stripper.flush(), "Plus a tail without newline")
        self.assertEqual(stripper.flush(), "")
        self.assertEqual(stripper.malformed, 0)

    def test_light_notice_is_the_fixed_bilingual_line(self) -> None:
        self.assertEqual(light_notice("zh"), "有一条动作提议格式不对，已忽略")
        self.assertEqual(light_notice("en"), "One action proposal was malformed and ignored")
        self.assertEqual(light_notice("other"), "One action proposal was malformed and ignored")


if __name__ == "__main__":
    unittest.main()
