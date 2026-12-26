"""Disposable Studio assistant workspaces and scripted model replies.

For action tests, ``repo_a, repo_b = make_workspace_pair(root)`` creates two
fresh Git repos. Point both servers at ``root / "credentials.json"`` to load
the same fixed model catalog. Compare ``snapshot_side_effects(repo)`` before
and after a proposal. Patch ``web_assistant.chat_completions`` with
``ScriptedModel(...).http`` for either HTTP tier and
``assistant.run_read_only_cli`` with ``ScriptedModel(...).cli`` for the CLI tier.

Create a Studio server with a fresh temporary repo and sibling credentials and
settings files. Seed its own StateStore before serving requests.

    repo = root / "repo"
    credentials = root / "credentials.json"
    settings = root / "assistant_config.json"
    with create_server(repo, port=0, credentials_path=credentials,
                       assistant_config_path=settings) as studio:
        runs = seed_runs(studio.store, repo, credentials)
        view_a = {"route": "#/build", "run_id": runs.run_a, "task_id": runs.failed_task_id}
        view_b = {"route": "#/build", "run_id": runs.run_b}
        with assistant_mock_model() as model:
            api = ApiConfig(base_url=model.base_url, model="fixture")
            probe = ProbeResult(True, True, True, True, "2026-12-06T00:00:00Z")
            assistant_config.save(AssistantConfig(
                mode="api", api=api, probes={(api.base_url, api.model): probe},
            ), settings)
            studio.serve_forever()

M4-T2 can reuse the views for all three online tiers, compare A's answer with
``GET /api/runs/<A>/handoffs``, and inspect ``model.requests`` for scope and
usage assertions. Set both tool flags on ``ProbeResult`` to false for HTTP
prefetch. For CLI prefetch, set ``codex_sub``'s command to the path returned by
``write_stub_cli(root / "bin", calls_path=root / "cli.jsonl")`` and patch
``cli_registry.resolve_cli_binary`` to return that path for ``codex``. The
optional JSONL file captures one prompt per answer call.

M4-T3 can publish the seeded run IDs, task ID and gate facts in its browser
fixture manifest. A's answer has a fenced command for the Markdown copy button.
To exercise Stop, pass a ``server_script(request, reply)`` that returns
``dataclasses.replace(reply, delay_sec=10)`` for a dedicated stop-test prompt
and returns ``reply`` for ordinary requests.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from tests.http_mock_server import MockChatCompletionsServer, MockResponse, RecordedRequest
from vibebaton.assistant_cli import CancellationSignal, ReadOnlyCliResult
from vibebaton.assistant_transport import ChatMessage, ToolCall, ToolSpec, TransportResult
from vibebaton.config import ProviderConfig, find_config_path, load_config
from vibebaton.db import StateStore, run_directory
from vibebaton.evidence import record_gate_receipts
from vibebaton.gates import GateCommandResult
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus


@dataclass(frozen=True)
class SeededRuns:
    run_a: str
    run_b: str
    failed_task_id: str
    verify_cmd: str
    exit_code: int
    log_key: str


def _fixture_git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", str(repo), "-c", "core.hooksPath=.git/hooks",
         "-c", "core.excludesfile=.git/info/exclude", "-c", "core.autocrlf=false", "-c", "commit.gpgSign=false",
         "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
        check=True, capture_output=True, timeout=15,
    ).stdout


def seed_runs(store: StateStore, repo: Path, credentials: Path) -> SeededRuns:
    """Initialize a fresh temporary Git repo and seed its caller-owned store."""
    repo.mkdir(parents=True, exist_ok=True)
    credentials.parent.mkdir(parents=True, exist_ok=True)
    if not credentials.exists():
        credentials.write_text("{}\n", encoding="utf-8")

    rfc = repo / "README.md"
    rfc.write_text("# Invoice export fixture\n\nCheck the export checksum.\n", encoding="utf-8")
    (repo / ".gitignore").write_text("/.baton/\n", encoding="utf-8")
    check = repo / "verify_export.py"
    exit_code = 17
    check.write_text(
        "for row in range(1, 1001):\n"
        "    print(f'Checking exported invoice row {row:04d}')\n"
        "print('FAIL: fixture export checksum differs')\n"
        f"raise SystemExit({exit_code})\n",
        encoding="utf-8",
    )
    for args in (("init", "-q", "-b", "main"), ("add", ".gitignore", rfc.name, check.name),
                 ("commit", "-qm", "Initialize assistant fixture")):
        _fixture_git(repo, *args)

    result = subprocess.run([sys.executable, check.name], cwd=repo, capture_output=True,
                            encoding="utf-8", timeout=15)
    if result.returncode != exit_code:
        raise RuntimeError(f"Fixture check exited {result.returncode}: {result.stderr}")

    command = f"python {check.name}"
    task = TaskSpec("M1-T01", "Verify the invoice export", allowed_paths=[check.name], verify_cmd=command)
    milestone = MilestoneSpec("M1", "Invoice export", tasks=[task])
    a = store.create_run(repo, rfc, run_id="run-20261206-130001-a11ce0")
    b = store.create_run(repo, rfc, run_id="run-20261206-130002-b0b000")
    store.register_plan(a, PlanDAG("v1.0", "standard", [milestone]))
    log_key = f"task-{task.id}-a11ce000-1"
    store.log_event(a, "gate_started", task_id=task.id, milestone_id=milestone.id, payload={
        "scope": "task", "target_id": task.id, "index": 1, "total": 1,
        "command": command, "timeout_sec": 1800, "log_key": log_key,
    })
    duration_sec = 0.1
    log = run_directory(repo, a) / "gates" / f"{log_key}.log"
    log.parent.mkdir(parents=True)
    footer = f"\n[vibebaton] gate exit {exit_code} after {duration_sec:.1f}s\n"
    log.write_bytes((result.stdout + result.stderr + footer).encode("utf-8"))
    gate = GateCommandResult(command=command, passed=False, exit_code=result.returncode,
                             stdout=result.stdout, stderr=result.stderr, duration_sec=duration_sec)
    record_gate_receipts(store, a, "task", task.id, [gate], task_id=task.id, milestone_id=milestone.id)
    store.update_task(a, task.id, status=TaskStatus.FAILED, attempts=1, last_error="Verification gate failed")
    store.update_milestone(a, milestone.id, TaskStatus.FAILED)
    store.update_run_status(a, RunStatus.FAILED)
    store.update_run_status(b, RunStatus.FAILED)
    return SeededRuns(a, b, task.id, command, exit_code, log_key)


_USAGE = {"prompt_tokens": 11, "completion_tokens": 3}
_CONVERSATION_HEADER = "\n\nConversation data (JSON):\n"


WORKSPACE_RUN_IDS = ("run-20261206-140001-a11ce0", "run-20261206-140002-b0b000")
WORKSPACE_MODEL = "gpt-6.2-sol"
WORKSPACE_FAST_MODEL = "gpt-6.2-astra"
_WORKSPACE_CONFIG = f"""# Studio action fixture
[policies]
budget_profile = "balanced" # Project default
require_human_approval_at = ["milestone_signoff", "final_merge"]

[limits]
max_invocations = 25
max_model_minutes = 0.0
max_reported_cost_usd = 5.0

[providers.codex_sub]
type = "cli"
command = ["codex", "exec", "--model", "{{model}}"]

[roles.L0]
provider = "codex_sub"
model = "{WORKSPACE_MODEL}@high"
"""


def make_workspace_pair(tmp: Path) -> tuple[Path, Path]:
    """Make two clean workspaces with identical TOML and distinct running runs."""
    tmp = tmp.resolve()
    repos = tmp / "A", tmp / "B"
    for repo, run_id in zip(repos, WORKSPACE_RUN_IDS):
        repo.mkdir(parents=True)
        (repo / "baton.toml").write_bytes(_WORKSPACE_CONFIG.encode("utf-8"))
        (repo / ".gitignore").write_bytes(b"/.baton/\n")
        rfc = repo / "README.md"
        rfc.write_bytes(b"# Studio action fixture\n")
        _fixture_git(repo, "init", "-q", "-b", "main")
        _fixture_git(repo, "add", ".gitignore", "baton.toml", rfc.name)
        _fixture_git(repo, "commit", "-qm", "Initialize Studio action fixture")
        store = StateStore(repo / ".baton" / "state.sqlite", workspace=repo)
        store.create_run(repo, rfc, run_id=run_id)
        store.update_run_status(run_id, RunStatus.RUNNING)

    catalog = {
        "models": [], "retired_ids": [], "cli_declared": {}, "feed_efforts": {},
        "cli_models": {"codex_sub": {WORKSPACE_MODEL: ["high"], WORKSPACE_FAST_MODEL: ["high", "xhigh"]}},
        "cli_speeds": {"codex_sub": {WORKSPACE_MODEL: [], WORKSPACE_FAST_MODEL: ["fast"]}},
    }
    (tmp / "model_catalog_cache.json").write_text(json.dumps(catalog), encoding="utf-8")
    return repos


@dataclass(frozen=True)
class SideEffectsSnapshot:
    events: tuple[tuple[object, ...], ...]
    run_states: tuple[tuple[str, str], ...]
    baton_toml: bytes
    git_status: bytes
    baton_files: tuple[str, ...]


def snapshot_side_effects(repo: Path) -> SideEffectsSnapshot:
    """Read the construction state without invoking StateStore's lock reaper."""
    repo = repo.resolve()
    config_path = find_config_path(repo)
    db_path = repo / load_config(config_path).daemon.db_path
    with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=rw", uri=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        events = tuple(connection.execute("SELECT * FROM events ORDER BY id"))
        run_states = tuple(connection.execute("SELECT id, status FROM runs ORDER BY id"))
    baton = repo / ".baton"
    assistant_dir = baton / "assistant"
    return SideEffectsSnapshot(
        events=events, run_states=run_states, baton_toml=config_path.read_bytes(),
        git_status=_fixture_git(repo, "status", "--porcelain"),
        baton_files=tuple(sorted(
            path.relative_to(baton).as_posix() for path in baton.rglob("*")
            if assistant_dir not in path.parents and path.is_file()
        )),
    )


@dataclass(frozen=True)
class ScriptedReply:
    """One model reply. A tuple of strings is streamed as individual deltas."""

    text: str | tuple[str, ...] = ""
    tool_calls: tuple[ToolCall, ...] = ()
    wait_for: threading.Event | None = None

    @property
    def chunks(self) -> tuple[str, ...]:
        return (self.text,) if isinstance(self.text, str) else self.text


class ScriptedModel:
    """Replay model replies in order and capture the input to each model call.

    Use ``http`` for tool and prefetch transport and ``cli`` for CLI prefetch.
    ``started`` signals that the request was recorded before a blocked reply.
    """

    def __init__(self, replies: Iterable[ScriptedReply | str]) -> None:
        self._replies = deque(ScriptedReply(reply) if isinstance(reply, str) else reply for reply in replies)
        self._lock = threading.Lock()
        self.requests: list[tuple[ChatMessage, ...] | str] = []
        self.started = threading.Event()

    def _reply(self, request: tuple[ChatMessage, ...] | str) -> ScriptedReply:
        with self._lock:
            if not self._replies:
                raise AssertionError("The scripted model received an unexpected call")
            reply = self._replies.popleft()
            self.requests.append(request)
        self.started.set()
        if reply.wait_for is not None and not reply.wait_for.wait(15):
            raise AssertionError("The scripted model reply was not released")
        return reply

    def http(
        self,
        *,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        on_delta: Callable[[str], None] | None = None,
        cancel_token: CancellationSignal | None = None,
        **options: object,
    ) -> TransportResult:
        reply = self._reply(tuple(messages))
        if cancel_token is not None and cancel_token.cancelled:
            return TransportResult(cancelled=True)
        if reply.tool_calls and not tools:
            raise AssertionError("Tool calls require the tool tier")
        if on_delta is not None:
            for chunk in reply.chunks:
                if chunk:
                    on_delta(chunk)
        return TransportResult(
            text="".join(reply.chunks), tool_calls=list(reply.tool_calls), usage=_USAGE.copy(),
            finish_reason="tool_calls" if reply.tool_calls else "stop",
        )

    def cli(
        self, provider: ProviderConfig, model: str, effort: str | None, prompt: str,
        cancel: CancellationSignal | None,
    ) -> ReadOnlyCliResult:
        reply = self._reply(prompt)
        if cancel is not None and cancel.cancelled:
            return ReadOnlyCliResult(model, "", None, True)
        if reply.tool_calls:
            raise AssertionError("Tool calls require the tool tier")
        return ReadOnlyCliResult(
            model, "".join(reply.chunks), {**_USAGE, "cached_tokens": 0, "cost_usd": None}, False,
        )


def _object(value: object) -> dict[str, object]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _objects(value: object) -> list[dict[str, object]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _current_turn(messages: object) -> tuple[dict[str, object], list[dict[str, object]]]:
    conversation = _objects(messages)
    for index in range(len(conversation) - 1, -1, -1):
        if conversation[index].get("role") == "user":
            return _object(conversation[index].get("content")), conversation[index + 1:]
    return {}, []


def _result_data(result: object) -> dict[str, object]:
    envelope = _object(result)
    return _object(envelope.get("data")) if envelope.get("ok") is True else {}


def _gate_answer(run_id: str, task_id: object, receipts: object) -> str:
    if not isinstance(task_id, str):
        return ""
    for receipt in reversed(_objects(receipts)):
        command, code = receipt.get("command"), receipt.get("exit_code")
        if isinstance(command, str) and type(code) is int and code != 0:
            return (
                f"### Failure evidence\n\nRun `{run_id}` stopped at task `{task_id}`.\n\n"
                f"- Exit code `{code}`\n\n```sh\n{command}\n```\n\n"
                "Open **Gates** in **Build** to review the receipt and output."
            )
    return ""


def _answer_from_facts(facts: dict[str, object], *, viewed_run: str | None = None) -> str:
    state = _result_data(facts.get("get_run_state"))
    detail = _result_data(facts.get("get_task_detail"))
    diagnosis = _result_data(facts.get("get_failure_diagnosis"))
    failure = _object(diagnosis.get("facts"))
    run = _object(state.get("run")) or _object(failure.get("run"))
    run_id = run.get("run_id") or detail.get("run_id")
    if not isinstance(run_id, str) or (viewed_run is not None and run_id != viewed_run):
        return "Select a run to review its recorded evidence."

    if detail.get("run_id") == run_id:
        answer = _gate_answer(run_id, detail.get("task_id"), detail.get("receipts"))
        if answer:
            return answer
    if diagnosis.get("run_id") == run_id:
        for task in _objects(failure.get("failed_tasks")):
            answer = _gate_answer(run_id, task.get("task_id"), task.get("gate_receipts"))
            if answer:
                return answer
    status = run.get("status") or detail.get("status")
    known = f"Run `{run_id}` is `{status}`. " if isinstance(status, str) else f"Run `{run_id}`. "
    return known + "A gate receipt or diagnosis is needed to explain the failure. Check **Gates** in **Build**."


def _model_response(request: object) -> MockResponse:
    payload = _object(request)
    question, after_question = _current_turn(payload.get("messages"))
    view = _object(question.get("current_view"))
    run_id = view.get("run_id")
    calls: list[dict[str, object]] = []
    if isinstance(run_id, str) and run_id:
        facts = {call_id: message.get("content") for message in after_question
                 if message.get("role") == "tool" and isinstance(call_id := message.get("tool_call_id"), str)}
        if facts or not payload.get("tools"):
            answer = _answer_from_facts(facts or _object(question.get("current_view_facts")), viewed_run=run_id)
        else:
            run_args = {"run_id": run_id}
            task_id = view.get("task_id")
            target = ("get_task_detail", {**run_args, "task_id": task_id}) if task_id else (
                "get_failure_diagnosis", run_args)
            for name, args in (("get_run_state", run_args), target):
                calls.append({"id": name, "type": "function",
                              "function": {"name": name, "arguments": json.dumps(args)}})
            answer = ""
    else:
        answer = _answer_from_facts(_object(question.get("current_view_facts")))

    reason = "tool_calls" if calls else "stop"
    if payload.get("stream"):
        if calls:
            deltas = [{"tool_calls": [{**call, "index": index} for index, call in enumerate(calls)]}]
        else:
            middle = len(answer) // 2
            deltas = [{"content": answer[:middle]}, {"content": answer[middle:]}]
        return MockResponse(sse_chunks=[
            *({"choices": [{"delta": delta}]} for delta in deltas),
            {"choices": [{"delta": {}, "finish_reason": reason}], "usage": _USAGE},
        ])
    message = {"content": None, "tool_calls": calls} if calls else {"content": answer}
    return MockResponse.from_json({"choices": [{"message": message, "finish_reason": reason}], "usage": _USAGE})


ServerScript = Callable[[RecordedRequest, MockResponse], MockResponse]


class _ModelResponses(deque[MockResponse]):
    """The shared mock server records the request under its lock before popping a reply."""

    def __init__(self, requests: list[RecordedRequest], script: ServerScript | None) -> None:
        super().__init__()
        self.requests = requests
        self.script = script

    def __bool__(self) -> bool:
        return True

    def popleft(self) -> MockResponse:
        request = self.requests[-1]
        reply = _model_response(request.json_body)
        return self.script(request, reply) if self.script is not None else reply


def assistant_mock_model(server_script: ServerScript | None = None) -> MockChatCompletionsServer:
    """Build replies from the latest request and pass them through an optional script."""
    server = MockChatCompletionsServer(())
    server._responses = _ModelResponses(server.requests, server_script)
    return server


def write_stub_cli(directory: Path, *, calls_path: Path | None = None) -> Path:
    """Write a Codex-compatible launcher that answers from prefetched stdin facts."""
    from tests.test_assistant_cli import _write_launcher

    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    checkout = Path(__file__).resolve().parents[1]
    script = directory / "assistant_stub_cli.py"
    record = str(calls_path.resolve()) if calls_path is not None else None
    script.write_text(
        "import sys\n"
        "sys.dont_write_bytecode = True\n"
        f"sys.path[:0] = {[str(checkout), str(checkout / 'src')]!r}\n"
        "from tests.assistant_fixtures import _stub_cli_main\n"
        f"_stub_cli_main({record!r})\n",
        encoding="utf-8",
    )
    return _write_launcher(directory, script)


def _stub_cli_main(record: str | None) -> None:
    if sys.argv[1:2] != ["exec"]:
        print("Fixture Codex is ready.")
        return
    prompt = sys.stdin.buffer.read().decode("utf-8")
    if record is not None:
        with Path(record).open("a", encoding="utf-8") as calls:
            calls.write(json.dumps({"prompt": prompt}) + "\n")
    _, header, data = prompt.partition(_CONVERSATION_HEADER)
    question, _ = _current_turn(json.loads(data) if header else [])
    answer = _answer_from_facts(_object(question.get("current_view_facts")))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": answer}}))
    print(json.dumps({"type": "turn.completed", "usage": {
        "input_tokens": _USAGE["prompt_tokens"], "output_tokens": _USAGE["completion_tokens"],
    }}))
