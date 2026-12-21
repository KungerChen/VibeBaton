"""Suggested follow-up prompts for Studio assistant answers."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .assistant import SessionMode, TurnState
    from .assistant_tools import AssistantView
    from .db import StateStore


def next_suggestions(
    mode: SessionMode, turn: TurnState, view: AssistantView, store: StateStore, failed: bool,
) -> list[str]:
    """Return follow-up prompts for a finished answer, or none when it asked a question."""
    zh = view.get("locale") == "zh"
    events = (*turn.emitted_events, *turn.events)
    if any(kind == "question" for kind, _ in events):
        return []
    if mode == "temporary":
        return (
            ["能举个例子吗？", "请用更简单的话解释。", "请总结要点。"] if zh
            else ["Can you give an example?", "Can you explain that more simply?", "Summarize the main points."]
        )
    if any(kind == "card" for kind, _ in events):
        return (["这项变更有什么影响？", "执行后该怎么验证？"] if zh
                else ["What would this change affect?", "How can I verify the result?"])
    run_id = view.get("run_id")
    if run_id:
        for event in reversed(store.get_events(run_id, limit=8)):
            milestone = event.get("milestone_id")
            if event.get("kind") == "milestone_rejected" and isinstance(milestone, str):
                return (
                    [f"{milestone} 为什么被退回？", "下一步要检查什么？"] if zh
                    else [f"Why was {milestone} sent back?", "What should I check next?"]
                )
            if event.get("kind") == "milestone_gate_failed":
                return (["哪项门禁没有通过？", "给我看相关证据。"] if zh
                        else ["Which gate failed?", "Show me the relevant evidence."])
        if failed:
            return (["失败发生在哪一步？", "给我看相关证据。"] if zh
                    else ["Where did the run fail?", "Show me the relevant evidence."])
        return (["目前进展到哪一步？", "下一步需要我做什么？"] if zh
                else ["How far has the run progressed?", "What needs my attention next?"])
    return (["帮我梳理当前工作区的进展。", "接下来有哪些待确认事项？"] if zh
            else ["Summarize progress in this workspace.", "What decisions are pending?"])


_next_suggestions = next_suggestions
