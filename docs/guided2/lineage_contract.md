# Run lineage contract

This contract defines the M1 database foundation and the Git interfaces for
subsequent lineage tasks. A `StateStore` normally belongs to one repository's
`.baton/state.sqlite`.

## Run columns

The five columns are nullable `TEXT`. On open, `PRAGMA table_info(runs)` guides
additive `ALTER TABLE` operations; existing columns and rows are preserved.
Repeated and concurrent opens are supported. Legacy rows have `NULL` in each
newly added column.

| Column | Meaning |
| --- | --- |
| `parent_run_id` | ID of the immediate previous run; `NULL` for a root or legacy run. |
| `base_ref` | Repository ref used as the integration target, normally `main`. |
| `start_sha` | Full commit SHA at which this run's work begins. For a revision, this is the parent's `result_sha`. |
| `result_sha` | Full commit SHA containing the reviewable result of this run; `NULL` until recorded. |
| `launch_request_id` | Client launch key. A partial unique index permits multiple `NULL` values and rejects duplicate non-`NULL` keys. |

The schema adds no parent foreign key to legacy tables. The chain reader detects
missing parents and cycles. The current `create_run` signature remains
unchanged: recording a launch key atomically with run creation and handling a
uniqueness conflict are responsibilities of the later launch implementation.
The unique index and lookup alone do not make the launch endpoint idempotent.

## Status transitions to `SUPERSEDED`

| Current status | May become `SUPERSEDED`? | Meaning |
| --- | --- | --- |
| `PENDING`, `PLANNING`, `RUNNING` | Yes | The caller must first stop scheduling and settle in-flight work. |
| `PAUSED`, `WAITING_HUMAN`, `READY_FOR_FINAL_GATE` | Yes | A revision replaces the existing run. |
| `COMPLETED`, `FAILED` | No | These already have a terminal outcome. |
| `SUPERSEDED` | Already terminal | Repeating the operation is a no-op; no transition out is allowed. |

The database conditionally performs the transition and sets `finished_at` once.
`update_run_status` and `record_human_decision` raise `ValueError` if they would
change a superseded run's status. A request to supersede a completed or failed
run also raises `ValueError`. Existing handling of other states is unchanged.
These database guards do not stop a worker or independently protect the HTTP,
CLI, and engine entry points; those lifecycle guards belong to M1-T3 and M1-T4.

## Database interfaces

```python
StateStore.set_run_lineage(
    run_id: str, *, parent_run_id: str | None,
    base_ref: str | None, start_sha: str | None,
) -> None
StateStore.set_run_result_sha(run_id: str, sha: str) -> None
StateStore.mark_run_superseded(run_id: str) -> None
StateStore.get_run_by_launch_request_id(request_id: str) -> dict[str, Any] | None
StateStore.get_active_run() -> dict[str, Any] | None
StateStore.get_run_lineage_chain(run_id: str) -> list[dict[str, Any]]
```

The setters update the named row and its `updated_at`; an unknown ID is a no-op,
consistent with existing run updates. `get_active_run` searches the entire
store for the newest `PENDING`, `PLANNING`, `RUNNING`, `PAUSED`,
`WAITING_HUMAN`, or `READY_FOR_FINAL_GATE` row, breaking timestamp ties by
newest inserted row. It returns `None` when none exists. It is a lookup, not an
atomic single-active-run reservation; callers that share a store across
repositories must account for that scope.

Studio, CLI and MCP open a workspace-scoped store. Their run lookups, history,
briefing and control commands use the selected repository even when its
configuration points at a database shared with another project.

`get_run_lineage_chain` reads one consistent snapshot and returns complete run
rows ordered root first and requested run last. An unknown requested ID returns
`[]`; a missing ancestor or cycle raises `ValueError`. A caller that creates a
revision and supersedes its parent must arrange those writes in one transaction.

### Plan inputs and task identity

Task and milestone IDs must each form one portable filename and Git branch
component. Task IDs are unique across the plan under case-insensitive comparison,
as are milestone IDs within their own namespace. Unicode IDs are supported.
`allowed_paths`, `depends_on`, `acceptance_criteria`, and `gate_commands` are
arrays of strings. A task's golden example is read from its own worktree.

A supplied plan file is required at launch and execution. Relative plan
paths are resolved in the selected repository first, with an existing file
relative to the caller's working directory accepted as a fallback. Once a plan
is registered, resuming checks milestone order, task IDs, milestone assignments
and dependency sets against the recorded plan. A mismatch stops execution with
instructions to restore the plan or replan. Model choices may change independently.

## SHA vocabulary

```text
main at launch:  A
first run:       A --work--> B          start_sha=A, result_sha=B
revision run:    B --work--> C          start_sha=B, result_sha=C
```

`A` is the root run's starting base commit, `B` is the first run's result, and
`C` is the revision result. Further revisions repeat the same parent-result to
child-start relation. For unmerged work, undoing the latest revision moves the
run branch from `C` to `B`; abandoning the whole chain moves it from `C` to
`A`. The intended resulting commit is exact, not merely an equivalent tree.

`main` can remain at `A` while revisions begin at `B` or `C`. Compare its
current head with the root's recorded base `A` when detecting base drift; a
revision's `start_sha` is not the base drift baseline. If `main` moves, later
tasks must re-integrate and rerun gates before updating the base ref.

## Git interfaces

```python
class LineageIntegrationResult(TypedDict):
    integrated_sha: str | None
    conflicts: list[str]

resolve_ref_sha(repo: Path, ref: str = "main") -> str
create_run_branch_at(repo: Path, branch: str, sha: str) -> str
has_ref_advanced(repo: Path, base_ref: str, recorded_sha: str) -> bool
integrate_in_isolated_worktree(
    repo: Path, base_ref: str, result_sha: str, *, worktree_root: Path | None = None,
) -> LineageIntegrationResult
revert_range(repo: Path, branch: str, from_sha: str, to_sha: str) -> str
reset_branch_to(repo: Path, branch: str, commit: str) -> str
is_head_commit(repo: Path, branch: str, commit: str) -> bool
```

- `resolve_ref_sha` returns a full commit SHA; invalid refs raise `GitError`.
- `create_run_branch_at` creates or resets a run branch to the specified SHA
  and returns its branch name. It refuses to move a checked-out branch.
- `has_ref_advanced` compares the resolved base with the recorded SHA; any
  mismatch, including a rewrite or rewind, counts as drift.
- `integrate_in_isolated_worktree` merges the result onto the selected base in
  a disposable worktree. `base_ref` accepts a commit SHA as well as a ref.
  Success returns `{"integrated_sha": sha, "conflicts": []}`;
  a conflict returns `{"integrated_sha": None, "conflicts": paths}`. Other
  Git failures raise `GitError`. Cleanup runs in both cases. Neither the user's
  worktree nor the base ref is changed. The returned commit contains both the
  selected base and the result in its ancestry (either may equal the returned
  SHA). To protect an advancing base, resolve it to a SHA, pass that immutable
  SHA as `base_ref`, run gates on the returned SHA, and use an atomic
  compare-and-swap to advance the branch only if it still points to that SHA.
- `revert_range` is an exact ref rewind for an **unmerged run branch**. It
  requires the current branch head to equal `from_sha` and `to_sha` to be an
  ancestor, then returns the full target SHA. It does not create a `git revert`
  commit. On a failed precondition it raises `GitError` without moving the ref.
- `reset_branch_to` restores the branch and checkout together, asking Git to
  preserve ignored files that would collide with the target. Tracked edits
  anywhere and untracked work outside `.baton/` block rollback. It
  returns the supplied commit string. For merged undo, the caller must first
  verify that the merge commit remains the base head and protect against races.
- `is_head_commit` compares the resolved commit to the current branch head.

All interfaces except the already-existing `reset_branch_to` are stubs for
M1-T2. No Git lineage integration, endpoint, or engine lifecycle is claimed as
implemented by this task.

## Implementation record: 20261126-052219-m1-t1-lineage-contract

- 2026-11-26 05:22 PST; branch `baton/e33e97/m1-t1`, base
  `df387eb59fd8ab085f97ed2a4d4d2e0525eeb731`. Scope: the six M1-T1 allowed paths.
- Added the migration, DB helpers, terminal-status guards, Git contracts, and
  offline test fixtures. Preserved the existing `reset_branch_to` implementation
  and public signatures. A concurrent legacy-open test exposed a WAL lock race;
  initialization now retries busy/locked SQLite errors within a bounded window.
- The specified command passed 19 tests. In the worktree, full discovery ran
  800 tests with five skips and one error: the existing full-stack test's Vite
  build could not write through the shared `web/node_modules` junction outside
  the sandbox. A build using Vite's runner config loader succeeded in a temp
  directory with a chunk-size warning. The full suite was repeated in a temp
  copy of 399 hash-checked project files with those built assets: 800 tests,
  five skips, and one failure in `test_serves_built_canvas_and_stage3_api`.
  That unchanged test expects an ICO with three images; the unchanged baseline
  asset and the built asset both have eight. The same pre-existing mismatch is
  documented in `LOG.md` L0005. The remaining assertions in that test were not
  reached; the full-suite acceptance criterion is therefore not met.
- Status: implementation self-tested, full gate blocked by the existing test
  and asset mismatch, pending review. M1-T2 through M1-T5 remain responsible
  for the Git, engine, API and end-to-end lineage workflows. Correcting the
  unrelated full-stack assertion requires scope beyond the six allowed paths.
  The base commit and worktree diff are the rollback reference; no new commit
  has been made.
- Temporary verification copy: `C:\Users\A\AppData\Local\Temp\vibebaton-m1t1-zxz1bqsm`.
  Cleanup remains pending because the automatic execution policy rejected the
  scoped recursive delete as "blocked by policy".

## Guided HTTP lineage contract

The implementation below supersedes the M1-T1 stub statements above. New runs
started in a Git repository use the engine's per-run branch and immutable RFC
snapshot. They currently use `main` as `base_ref`. Pre-lineage runs and starts
outside a Git repository retain the legacy canvas behavior.

| Method and route | Request | Success |
| --- | --- | --- |
| `POST /api/runs/start` | Existing launch fields; optional `launch_request_id: string` | `201 {run_id, daemon_pid, status: "STARTED"}`. A replay returns `200 {run_id, daemon_pid: null, status, reused: true}`. |
| `GET /api/runs`, `/api/runs/latest`, `/api/runs/{id}` | Existing query | Existing shapes; each run includes `parent_run_id`, `base_ref`, `start_sha`, and `result_sha`, each `string` or `null`. |
| `GET /api/runs/{run_id}/rfc` | Run ID | `200 {run_id, rfc}` with the immutable RFC snapshot saved for that run. |
| `POST /api/runs/{id}/finalize` | `{action: "revise", note: string}` | The revision response below; the parent is `SUPERSEDED`. |
| `POST /api/runs/{id}/request-changes` | `{note: string}` | Same revision response; also accepts a settled run stopped for replan. |
| `POST /api/runs/{id}/finalize` | `{action: "approve", note?: string, stash_dirty?: boolean, background?: boolean}` | The approval response below; requires `READY_FOR_FINAL_GATE`. A lineage approval with `background: true` returns `202` with an `approval` object instead. |
| `GET /api/runs/{id}/approval` | Run ID | `200 {run_id, approval}`; `approval` is `null` or the latest approval state below. |
| `POST /api/runs/{id}/rollback` | `{mode: "revert_revision" \| "abandon_all" \| "undo", note?: string}` | `{ok: true, run_id, mode, status: "PAUSED", restored_to, base_branch, base_head}`. |
| `POST /api/runs/{id}/finalize` | `{action: "rollback", note?: string}` | Merged `undo`, with the legacy `action` and `backup_tag` fields retained. |
| `POST /api/runs/{id}/stop-and-replan` | `{timeout_sec?: number}` | `{ok: true, status: "SUPERSEDED", run_id, failed_tasks, last_errors, current_sha, run_summary}`. |
| `POST /api/runs/{id}/control` | `{action: "resume"}` | Existing response; terminal, stopping and stale runs are rejected. |

The first launch response is unchanged. A nonempty launch key of at most 256
characters is unique in the state store. The run ID is derived from its key,
and a connection-local SQLite trigger records the key in the engine's creation
transaction. A replay returns the existing row without spawning another daemon,
even when the original payload is omitted. A replay reports the stored status;
it does not restart a daemon if the original process stopped after committing
the row and before spawning it.

For a lineage revision, the response is:

```json
{
  "ok": true, "run_id": "parent", "action": "revise",
  "status": "SUPERSEDED", "backup_tag": null, "base_branch": "main",
  "base_head": "A", "revisions_path": ".../revisions.md",
  "revision_run_id": "child", "revision_status": "PENDING", "daemon_pid": 4242
}
```

The child starts at the parent's recorded `result_sha`, inherits its mode and
model overrides, and includes the revision note in its RFC snapshot. Parent
supersession and child creation use the engine's database transaction. A stopped
parent can be used once by `request-changes`; `finalize` on any superseded run
returns `RUN_SUPERSEDED`. `revision_status` is the child's stored status when
the response is sent and may have advanced beyond `PENDING`.

For lineage approval the response is:

```json
{
  "ok": true, "run_id": "child", "action": "approve", "status": "COMPLETED",
  "backup_tag": "baton-backup/child", "base_branch": "main", "base_head": "M",
  "merged_commit": "M", "changed_files": ["feature.txt"],
  "reintegrated": true,
  "gates": [{"command": "python -m unittest", "passed": true, "exit_code": 0,
             "stdout": "", "stderr": "", "duration_sec": 1.0}]
}
```

Drift compares the current base with the **root** run's starting SHA. On drift,
the server integrates the recorded result onto the observed base in a detached
worktree and reruns every recorded task `verify_cmd` and milestone
`gate_commands` across the lineage in a detached worktree at that exact
integrated commit, running each distinct command once in first-recorded order. An empty configured list yields an empty `gates` list. The
base ref advances only after all gates pass: a Git reference transaction checks
both the observed base SHA and the recorded run-branch SHA. A changed base or
run branch requires a new approval attempt. A checked-out base is synchronized
only after a clean-checkout preflight; a base checked out in another worktree
is refused. Without drift, the previously gated result is advanced directly.
Git ref movement and the SQLite completion event are separate commits. If the
server stops or an I/O error occurs between them, inspect the base reflog, run
branch, and events before retrying finalization.

A lineage approval may run in the background. `POST /api/runs/{id}/finalize`
accepts two optional boolean fields for that: `stash_dirty` and `background`,
both `false` by default. A non-boolean value returns `400` for either field on
every action. Only a lineage approval uses them: a legacy approval, `revise`,
and `rollback` ignore both and keep their synchronous responses, and a lineage
approval without `background: true` keeps the synchronous `200` response above
and writes neither `final_gate_started` nor `gate_started`.

`stash_dirty` allows a lineage approval to begin with uncommitted workspace
changes. The server stashes them before approval. Dirty work without this field
returns `DIRTY_WORKTREE` with `dirty_files` and `dirty_entries`. If changes
remain after stashing, both approval paths return the same error, keep the stash,
and release the execution lock before any approval-start event. For a failed
background approval, the worker restores the stash only when the checkout
matches the recorded `source_ref` and `source_head`. The `source_ref` is
`null` for a detached HEAD. When restoration is skipped or fails,
`details.stash_restore_error` records the reason and
`details.stash_restore_guidance` explains recovery. `details.stashed` retains
the source and `stash_sha` for the existing stash-restore endpoint.

Successful and interrupted background approval reads return `stashed: null`
once the saved entry is gone. A checkout mismatch sets `restore_allowed: false`
and `restore_guidance` on the stash object. The restore endpoint rechecks
the original branch and expected commit, allowing the approved merge to
advance that branch. A mismatch returns `409 STASH_CHECKOUT_CHANGED`.
Restoration includes the Git index. A conflict keeps the stash for recovery.

A lineage approval with `background: true` performs the status, execution-lock,
lineage, result, and dirty-worktree checks in the request thread. It then
registers the approval for this server process, writes `final_gate_started`,
starts a `final-gate-<run_id>` daemon thread, and returns `202`:

```json
{
  "ok": true, "run_id": "child", "action": "approve",
  "status": "READY_FOR_FINAL_GATE",
  "approval": {
    "approval_id": "a1", "state": "running", "phase": "integrating",
    "started_at": 1764200000.0, "result_sha": "B"
  }
}
```

`status` is the run's status and is never `running`. `approval_id` is `a<n>`,
where `n` is one more than the run's existing `final_gate_started` count; the
execution lock keeps it unique across Studio processes. Integration and gates
run without `_launch_lock`; only the short completion transaction takes it. If
the thread cannot be started after `final_gate_started` is written, the server
records `final_gate_failed` with `INTERNAL_ERROR` and returns the generic `500`
response.

`GET /api/runs/{id}/approval` reports the latest `final_gate_started` for a
run without holding `_launch_lock`; an unknown run returns `404`. The response
is `{"run_id": string, "approval": null | object}`; a run with no
`final_gate_started` has `approval: null`. Every non-null approval has
`approval_id`, `started_at`, and the `result_sha` recorded at approval start,
plus one of these five state shapes:

```json
{"approval_id": "a1", "state": "running", "started_at": 1764200000.0,
 "result_sha": "B", "phase": "integrating"}
{"approval_id": "a1", "state": "running", "started_at": 1764200000.0,
 "result_sha": "B", "phase": "gating",
 "gate": {"index": 2, "total": 3, "command": "...",
          "log_key": "final-a1-2", "timeout_sec": 3600,
          "started_at": 1764200000.0, "event_id": 123}}
{"approval_id": "a1", "state": "succeeded", "started_at": 1764200000.0,
 "result_sha": "B",
 "result": {"ok": true, "run_id": "child", "action": "approve",
            "status": "COMPLETED", "backup_tag": "baton-backup/child",
            "base_branch": "main", "base_head": "M", "merged_commit": "M",
            "changed_files": ["feature.txt"], "reintegrated": true,
            "gates": [{"command": "python -m unittest", "exit_code": 0,
                       "passed": true, "duration_sec": 1.0,
                       "output_tail": ""}],
            "stashed": null}}
{"approval_id": "a1", "state": "failed", "started_at": 1764200000.0,
 "result_sha": "B", "code": "GATE_FAILED", "error": "...",
 "details": {"gates": [{"command": "python -m unittest", "exit_code": 7,
                        "passed": false, "duration_sec": 1.0,
                        "output_tail": "..."}]}}
{"approval_id": "a1", "state": "interrupted", "started_at": 1764200000.0,
 "result_sha": "B", "stashed": null}
```

The visibility rules use that latest start. A matching success remains
visible while the run is `COMPLETED` and that approval is still current.
A failure or interruption remains visible while the run is
`READY_FOR_FINAL_GATE` with the same `result_sha` as the start. A rollback or
another approval supersedes the attempt. Superseded attempts and all other
cases return `approval: null`.

Each Studio instance reads the run, approval events, and execution lock in
one SQLite snapshot. The instance that started the worker first checks its own
registry for the repository, run ID, and approval ID. It reports `running` until
that entry is removed, including the interval between execution-lock release
and registry removal. With no local registration, a matching
`final_gate_approved` or `final_gate_failed` yields `succeeded` or `failed`
under the visibility rules above. When no matching terminal event exists,
the live execution lock linked to the approval yields `running`, and the
absence of a live lock yields `interrupted` under the same visibility rules.
Conflicting writes still check the execution lock independently. The next
approval receives a new `approval_id`.

`phase` stays `integrating` until this approval writes its first final
`gate_started`; it is then `gating` through the commit lock and transaction.
`gate` is the last matching `gate_started` for the same `approval_id`, scope
`final`, and the run as `target_id`.

For `succeeded`, `result` carries the synchronous approval fields from the
`final_gate_approved` payload. `base_head` equals `merged_commit`,
`reintegrated` is the payload's `drifted`, and `changed_files` comes from the
payload. `gates` lists the `gate_receipt` events between that start and its
matching `final_gate_approved` with scope `final` and the run as `target_id`,
in order, converted to `BackgroundGate`.
`stashed` is the stash entry or `null`. For `failed`, `details` takes the
fields of the corresponding error response except `code` and `error`, and
includes stash and restore error information when applicable. When the
error response includes `gates`, each entry is converted to `BackgroundGate`
with `output_tail`. A gate whose startup callback or live log fails contributes
an `environment_error` result to `GATE_EXECUTION_FAILED` alongside any completed
commands. Each result has a matching `gate_receipt`. If live-log writing fails
during execution, process cleanup runs before the worker records the failure
and releases the execution lock.

A `BackgroundGate` is `evidence.receipt_payload()` with `scope` and
`target_id` removed:

```json
{"command": "python -m unittest", "exit_code": 126, "passed": false,
 "duration_sec": 0.01, "output_tail": "PermissionError: live log open denied",
 "environment_error": "PermissionError: live log open denied"}
```

`environment_error` is present when gate setup or execution could not complete.
The synchronous `gates` array above keeps the existing
`GateCommandResult` shape. If a command raises an OS or subprocess exception
to the synchronous suite, the response is `409 GATE_EXECUTION_FAILED` with
`code` and `error` only, and the suite writes zero `gate_receipt` events.

A background approval writes `final_gate_started` after registration with
actor `human`, the approval note as `message`, and payload
`{approval_id, stashed, result_sha, base_head}`. `base_head` is the base SHA
observed at approval start and `stashed` is the stash entry or `null`. The
start event and the execution lock's association with it commit together.
While the lock is live, Studio instances sharing the repository return
`409 RUN_BUSY` for pause, resume, stop and replan, rollback, revision via
`finalize` or `request-changes`, restoration of the approval's stash, and
switching away from the workspace. The initiating instance continues to
protect those operations and repeat approval while its registry entry exists.
Both revision endpoints check approval ownership before reading the lineage
or checking provider readiness and recheck the execution lock in the revision
creation transaction. Each final gate command writes `gate_started` with
actor `engine` and payload
`{scope: "final", target_id: run_id, index, total, command, timeout_sec,
log_key, approval_id}`, where `log_key` is `final-<approval_id>-<index>`. The
live log is `.baton/runs/<run_id>/gates/<log_key>.log`; the existing
`GET /api/runs/{id}/gate-logs/{log_key}` endpoint serves it. Log readers and
writers open regular files without following symbolic links or Windows
reparse points. Linked or unreadable logs return `404`; a log that has yet
to be created reads as empty. These per-gate events are written only on the
background path.

Once `final_gate_started` is written, a failure before `final_gate_approved`
commits writes `final_gate_failed` with actor `engine` and payload
`{approval_id, code, error, details}`. Known rejections such as `RUN_STALE`,
`BASE_MOVED`, and `DIRTY_WORKTREE` keep their code; an unexpected exception is
recorded as `INTERNAL_ERROR` with a traceback. The worker attempts stash
restoration once and retries `SQLITE_BUSY` and `SQLITE_LOCKED` when saving the
terminal event. Gate receipts from a background approval commit in one
transaction. On either SQLite error, the worker retries the entire receipt
transaction. After the receipts commit, `GATE_FAILED` and `GATE_EXECUTION_FAILED`
retain their original `details.gates`, including output from the failed command.
If worktree or temporary-directory cleanup also fails,
`details.worktree_cleanup_error` records `{worktree, errors: string[]}` with
the worktree path and cleanup errors. When the gates pass and cleanup fails,
the worker records their receipts and returns `GIT_ERROR` before publication.
The execution lock stays held through the terminal event write.

The run stays `READY_FOR_FINAL_GATE` after a failure. Each background Git
publication writes a unique reflog marker with the base ref update. A Git
rejection leaves the observed base ref in place. After a successful publication
or a timeout, the worker can undo the ref update only when the base still
points to the attempted target and the latest reflog entry carries the approval's
marker. It prepares a Git ref transaction with the attempted target as the
expected current SHA, reads the reflog while Git holds the ref lock, then
commits on a match or aborts on a mismatch. Both ref transactions use the
selected repository even if the Studio process inherited Git repository
environment variables. After a successful rollback it
reconciles the checkout while preserving local files. If publication ownership
cannot be confirmed or the ref or checkout needs attention,
`details.base_recovery` records `base_branch`, the pre-approval
`expected_head`, the approval's `published_head`, the observed `actual_head`
(or `null` if unreadable), `backup_tag`, and `guidance`. It includes
`ref_rollback_error`, `ref_read_error`, or `checkout_restore_error` when
applicable. An external commit remains on the branch.

For example, the background worker expects base `B` and wants to publish `C`.
Another Git process publishes `C` first. The worker's compare-and-swap fails,
the base stays at `C`, and `GET /approval` reports `BASE_MOVED`. If the worker
times out during the same race, the external reflog entry identifies the ref
update. The base stays at `C` and `details.base_recovery` identifies
`expected_head: B`, `published_head: C`, and `actual_head: C`.
The same rule preserves an external republication of `C` after the worker
publishes `C` and another process reverts it to `B`. The rollback transaction
sees the external reflog entry for `C` under the ref lock and aborts.

After the success transaction commits, later exceptions are logged. The
background path adds `approval_id` and `changed_files` to the existing
`final_gate_approved` payload.

`GET /api/runs/{run_id}/rfc` reads the recorded `rfc_snapshot_path` or the
run's `.baton/runs/{run_id}/00_RFC.md` when that field is empty. `rfc` is
`{text: string, truncated: boolean, bytes: number}` for a readable snapshot
and `null` otherwise. `bytes` is the full file size. `text` contains at most
the first 200,000 input bytes decoded as UTF-8, and `truncated` tells whether
the snapshot exceeded that limit. Unknown runs return `404` with
`{"error": string}`. The run ID selects the snapshot.

The recorded snapshot must belong to that run directory. An invalid or
redirected snapshot yields `null` in the evidence API and prevents execution
from substituting a different document. For a lineage run, the MCP final
package compares the root run's starting commit with the selected revision's
recorded result. A run still in progress uses its run branch.

For unmerged `revert_revision`, the current run branch moves from its recorded
result to the immediate parent's result (`C -> B`). `abandon_all` moves it to
the root start (`C -> A`). Both require a settled branch matching the recorded
result, move only that branch, update its `result_sha`, and pause the run. The
rollback event records both the original and restored SHAs. Merged `undo`
returns the base to the approval's `pre_merge_head` only while the approval's
merge commit remains the base head. This preserves commits integrated before
approval. If the base has advanced, the response provides `git revert` guidance
and leaves the ref and run status unchanged.

Lifecycle rejections use HTTP 409 with `{"error": string, "code": string}`.
Stable codes include `RUN_SUPERSEDED`, `RUN_STALE`, `RUN_BUSY`, `STOP_PENDING`,
`INTEGRATION_CONFLICT`, `GATE_FAILED`, `GATE_EXECUTION_FAILED`, `INVALID_GATES`,
`BASE_MOVED`, `BASE_CHECKED_OUT`, `DIRTY_WORKTREE`, `MERGE_NOT_HEAD`,
`LAUNCH_KEY_CONFLICT`, `LAUNCH_FAILED`, `REVISION_FAILED`, `INTEGRATION_FAILED`,
`GIT_ERROR`, and `INTERNAL_ERROR`. Conflict responses add `conflicts: [string]`
and `base_head`; gate failures add `gates: [GateCommandResult]`;
`MERGE_NOT_HEAD` adds `merged_commit`, `base_head`, and `guidance`. A stop
timeout retains the stop request and must be retried after execution settles.
Malformed input returns 400 and unknown run IDs return 404.

### Implementation record: 20261126-070746-m1-t4-guided-lineage-api

- 2026-11-26 07:07 PST; branch `baton/e33e97/m1-t4`, baseline `0c59e1a`.
  Authorized scope: the three M1-T4 paths. The project LOG and index are outside
  that whitelist, so this contract contains the traceable implementation record.
- Added transactional keyed launches, revision creation, drift integration and
  gates, guarded reference updates, explicit rollback modes, stop/replan and
  terminal/stale HTTP codes. Legacy rows retain the original finalization path.
- Baseline reproduction produced four rows for four concurrent identical keys
  and no per-run branch. The first combined gate passed 172 tests before the
  final reference-transaction and additional regression checks. An initial
  Windows reference transaction failed because text-mode stdin translated LF to
  CRLF; writing bytes fixed it. One interrupted test run briefly created an
  output file outside the whitelist; it was removed before rerunning the tests.
- Final verification: `python -m unittest tests.test_guided_lineage_api
  tests.test_guided_api tests.test_web_server -v` passed **178 tests** in
  109.212 seconds, including 18 lineage API tests. The tests use real temporary
  Git repositories, an in-process HTTP server, and a fake daemon spawner.
  `git diff --check` passed, and the final status contains only the three
  authorized paths.
- Status: self-tested, pending user acceptance. A real UI and daemon end-to-end
  run has not been performed. Rollback reference: baseline commit `0c59e1a`,
  the tracked-file diff, and the new untracked `tests/test_guided_lineage_api.py`.
  No commit or deployment has been made.

### Implementation record: 20261126-073955-m1-t5-lineage-e2e

- 2026-11-26, America/Los_Angeles; branch `baton/e33e97/m1-t5`, baseline
  `8aae5fd`. Scope: M1-T5's strict whitelist. Project LOG and its index are
  outside that whitelist, so this contract records the work.
- Added a cross-module test using the real HTTP server, engine, SQLite and Git.
  Local deterministic model subprocesses supply planning, task work and
  review; a test-only SQLite trigger checks the single-active-run invariant
  at each run insertion or status update. The two RFC acceptance criteria have
  named tests, including gate failure on an externally advanced base.
- The M1-R1 through M1-R4 review artifacts each report PASS and no blocking
  issues; their four suites passed 15 tests together. The specified
  `python -m unittest tests.test_lineage_e2e -v` passed six tests in 56.217 s.
  Core/config, CLI/MCP graph, presets and stdlib tests passed 35 tests;
  `--version` and `presets --validate` also passed.
- Full discovery in a temporary copy ran 873 tests in 462.985 s: one failure
  and five skips. Before the run, 407 tracked/current source files matched this
  worktree by SHA-256. Its Vite build used the runner config loader to avoid
  writing to the shared dependency junction. The only failure is the baseline
  `tests/test_web_fullstack.py:108` favicon assertion: the unchanged test
  expects three images while the unchanged committed icon has eight. An
  independent rerun reproduced it, and `LOG.md` L0005 records the mismatch.
  The test and asset are outside this task's whitelist. The temporary copy was
  removed; full output is at `%TEMP%/vibebaton-m1t5-full.log`.
- Status: self-tested, pending user acceptance; the full-suite acceptance gate
  remains blocked by the out-of-scope baseline failure. No backend wiring
  defect was found in these scenarios. The baseline commit and worktree diff
  are the rollback reference; no commit or deployment has been made.
