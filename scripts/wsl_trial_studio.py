"""Read the Studio gate that reserved this checkout. Never issue a gate receipt here."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from vibebaton.regression_lock import STUDIO_GATE, _full_run_root


def current_studio_gate(sha):
    context = json.loads(os.environ[STUDIO_GATE])
    root = Path.cwd().resolve()
    command = context["command"]
    if (Path(context["root"]) != root or context["sha"] != sha
            or _full_run_root(command, root) != root):
        raise RuntimeError("Wrong Studio checkout, candidate or regression command")
    if context["integrated"] is not None:
        # Final approval checks the combined commit. It cannot sign a milestone.
        if context["integrated"] != sha or context["db"]:
            raise RuntimeError("Expected the integrated commit")
        return dict(mode="integrated", command=command, gate=None, candidate=sha, ticket=context.get("ticket"))
    if not context["log"] or not context["db"]:
        raise RuntimeError("Missing Studio gate registration")
    log = Path(context["log"])
    run = log.parent.parent.name
    uri = Path(context["db"]).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("BEGIN")
        row = conn.execute("SELECT status,repo_path FROM runs WHERE id=?", (run,)).fetchone()
        if (not row or row[0] != "RUNNING"
                or log.parent != Path(row[1]).resolve() / ".baton/runs" / run / "gates"):
            raise RuntimeError("Inactive Studio run or mismatched log")
        record = conn.execute(
            "SELECT id,milestone_id,payload_json FROM events WHERE run_id=? AND kind='gate_started' "
            "AND json_extract(payload_json,'$.log_key')=? ORDER BY id DESC LIMIT 1", (run, log.stem),
        ).fetchone()
        if not record:
            raise RuntimeError("Missing Studio gate start")
        event, mid, raw = record
        gate = json.loads(raw)
        scope, target, index = gate["scope"], gate["target_id"], gate["index"]
        if gate["command"] != command or not 1 <= index <= gate["total"]:
            raise RuntimeError("Wrong command for open Studio gate")
        if scope == "milestone":
            row = conn.execute("SELECT gate_commands_json FROM milestones WHERE run_id=? AND id=?",
                               (run, mid)).fetchone()
            commands = [c for c in json.loads(row[0]) if c.strip()] if row else []
            if target != mid or len(commands) != gate["total"] or commands[index-1] != command:
                raise RuntimeError("Studio milestone command registration changed")
        suite = gate.get("gate_suite_id")
        if suite:
            from vibebaton.evidence import check_gate_candidate
            from vibebaton.review_repair import Candidate, NodeKey

            payload = gate["candidate"]
            candidate = Candidate(**{**payload, "node": NodeKey(**payload["node"])})
            if (candidate.node != NodeKey(run, scope, target) or candidate.candidate_sha != sha
                    or check_gate_candidate(candidate, root) != gate["checkout"]):
                raise RuntimeError("Changed sealed Studio candidate")
        claimed = False
        for kind, raw in conn.execute(
            "SELECT kind,payload_json FROM events WHERE run_id=? AND id>? AND kind IN "
            "('gate_started','gate_command_claimed','gate_receipt','gate_commands_finished',"
            "'gate_round_interrupted')", (run, event),
        ):
            later = json.loads(raw)
            if kind == "gate_command_claimed":
                if (suite and later.get("gate_suite_id") == suite and later.get("index") == index
                        and later.get("execution_owner") == gate.get("execution_owner")
                        and later.get("candidate") == gate["candidate"]):
                    claimed = True
            elif ((suite and later.get("gate_suite_id") == suite)
                  or (later.get("scope"), later.get("target_id")) == (scope, target)):
                raise RuntimeError("Studio gate is closed or superseded")
        if suite and not claimed:
            raise RuntimeError("Missing Studio command claim")
    if scope == "task":
        raise RuntimeError("Use named tests in task verification")
    return dict(mode="milestone" if scope == "milestone" else "gate", run=run, gate=event, ticket=context.get("ticket"),
                milestone=mid, index=index, command=command, candidate=sha, log_key=log.stem, suite=suite)
