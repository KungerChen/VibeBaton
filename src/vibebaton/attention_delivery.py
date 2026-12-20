"""每轮执行独立保留一次失败，释放执行锁后再决定外部投递。"""

import asyncio
import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from .schemas import RunStatus
from .notifier import AttentionEvent, should_notify

if TYPE_CHECKING:
    from .db import StateStore
    from .engine import OrchestrationEngine


@dataclass
class FailureDelivery:
    event: AttentionEvent | None = None
    diagnosis: dict[str, Any] | None = None
    reason: str | None = None
    recovered: bool = False
    event_id: int | None = None

    def record(self, store: "StateStore", event: AttentionEvent) -> None:
        if self.event:
            return
        payload = dict(category="failed", severity=event.severity, title=event.title,
                       message=event.message, action_hint=event.action_hint, channels=[])
        if event.deep_link:
            payload["deep_link"] = event.deep_link
        with store._connect() as conn:
            self.event_id = store._log_event_in_conn(
                conn, event.run_id, "human_attention_required", message=event.message,
                milestone_id=event.milestone_id, task_id=event.task_id,
                payload=payload,
            )
        self.event = event

    async def finish(self, engine: "OrchestrationEngine") -> None:
        if not self.event or self.recovered:
            return
        event, store = self.event, engine.store
        rid = event.run_id
        run = store.get_run(rid)
        if run["status"] != RunStatus.FAILED or run["archived_at"] is not None:
            return
        # 人工重试可能已再次失败，不能把上一轮诊断发给新一轮。
        with store._connect() as conn:
            if conn.execute("SELECT 1 FROM events WHERE run_id=? AND id>? AND kind='failure_retried' LIMIT 1",
                            (rid, self.event_id)).fetchone():
                return
        result = self.diagnosis or {}
        action = result.get("recommended_action") or {}
        hint = ""
        if action.get("kind") and not result.get("superseded"):
            hint = f"诊断建议：{action['kind']} {action.get('note') or ''}".rstrip()
        message = event.message
        if store.unattended_snapshot(rid):
            cause = {
                "repeat_after_auto_apply": "同一节点自动重试后再次失败。",
                "auto_apply_chain_limit": "本期剩余自动处理次数不足，未重试本批节点。",
                "undetermined": "诊断结论不确定。",
                "repair_stopped": "修复已停止，请核对回执和节点状态。",
            }.get(self.reason, "")
            message = cause + message
            if result:
                hint = " ".join(filter(None, (event.action_hint, hint)))
        receipt = dict(category="failed", attention_event_id=self.event_id, message=message, action_hint=hint, channels=[])
        try:
            settings = engine._attention_config().notifications
            if not should_notify("failed", settings):
                receipt["skipped_reason"] = "disabled"
            else:
                outcome = await asyncio.to_thread(
                    engine.notifier.notify, replace(event, message=message, action_hint=hint), settings,
                )
                receipt.update(channels=outcome.channels, skipped_reason=outcome.skipped_reason,
                               dispatched=outcome.dispatched)
        except Exception:
            receipt["error"] = "notification_failed"
            logging.getLogger("vibebaton.engine").warning("Attention notification failed for run %s (failed)", rid)
        finally:
            if receipt.get("dispatched") or receipt["channels"] or receipt.get("error") or receipt.get("skipped_reason"):
                store.log_event(rid, "attention_delivery", milestone_id=event.milestone_id, payload=receipt)
