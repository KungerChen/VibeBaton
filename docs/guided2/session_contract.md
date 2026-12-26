# Guided session and workflow contract

The Guided server stores workspace session state, recommends a workflow from
local readiness, and validates a selected lineup before a Guided launch. Studio
integration is handled separately.

## Session document

`<workspace>/.baton/guided/session.json` is UTF-8 JSON. The default document is:

```json
{
  "schema_version": 1,
  "active_stage": "setup",
  "workspace_path": null,
  "brainstorm": {
    "messages": [],
    "checklist": [],
    "latest_rfc_draft": "",
    "selected_l0_model": null,
    "has_online_draft": false
  },
  "workflow": {
    "mode": null,
    "lineup": {"roles": {}, "model_overrides": {}},
    "preset": null,
    "panel_enabled": false,
    "launch_request_id": null
  },
  "active_run_id": null,
  "open_human_gate": null,
  "open_drawer": null
}
```

| Field | Type and meaning |
| --- | --- |
| `schema_version` | Positive integer; new documents use `1`. |
| `active_stage` | `"setup"`, `"blueprint"`, `"build"`, or `"signoff"`. |
| `workspace_path` | String or `null`: the selected workspace path. |
| `brainstorm.messages` | Ordered array of `{role: "user" \| "assistant", content: string}`. |
| `brainstorm.checklist` | Array of `{id, status, value}`; `id` is `what`, `who`, `scope`, `limits`, or `done`, `status` is `clear`, `assumed`, or `open`, and `value` is a string. |
| `brainstorm.latest_rfc_draft` | String: latest editable RFC draft, including an unconfirmed draft. |
| `brainstorm.selected_l0_model` | String or `null`: selected L0 model override, e.g. `provider:model@effort`. |
| `brainstorm.has_online_draft` | Boolean: an online-generated draft exists in this session. |
| `workflow.mode` | `"interactive"`, `"overnight"`, `"panel"`, or `null` while unselected. |
| `workflow.lineup.roles` | Object mapping role names to provider IDs. |
| `workflow.lineup.model_overrides` | Object mapping role names to `provider:model@effort` strings. |
| `workflow.lineup.size` | Optional `"small"`, `"medium"` or `"large"`: the size of the recommendation this team came from. |
| `workflow.lineup.customized` | Optional boolean, absent means `false`: the user changed this team by hand (Blueprint team drawer). A customized team is kept by every recommendation. |
| `workflow.guided_selected_lineup` | Optional JSON string written by Setup: the confirmed team (`roles`, `model_overrides`, and `customized: true` when the user changed the setup recommendation by hand). Recommendations start from it. |
| `workflow.preset` | Preset ID string or `null`. |
| `workflow.panel_enabled` | Boolean: the selected panel setting. |
| `workflow.launch_request_id` | String or `null`: launch idempotency key. Save it before launch and reuse it for retries of the same launch intent; see [lineage contract](lineage_contract.md#guided-http-lineage-contract). |
| `active_run_id` | String or `null`: the run currently shown in Guided mode. |
| `open_human_gate` | `null` or `{run_id: string, task_id: string \| null}`; `null` task ID permits a run-level gate. |
| `open_drawer` | `null` or `{run_id: string, task_id: string}` for the open task drawer. |

The session records UI state and draft data. When restoring, fetch the current
run and gate status before displaying actions; stored gate state does not
authorize a decision or launch. A panel launch uses the existing run API's
`mode: "panel"`. Do not put credential values in this document.
The repository's current `.gitignore` does not exclude `.baton/guided/`;
the session can contain conversation and draft text that Git may report as
untracked. Manage the workspace's ignore rules before committing session data.

Python interfaces, all relative to the workspace root:

```python
default_session() -> GuidedSession
load_session(repo_path: str | Path) -> GuidedSession
save_session(repo_path: str | Path, session: GuidedSession) -> None
reset_session(repo_path: str | Path) -> GuidedSession
```

`load_session` returns independent defaults for a missing file, invalid UTF-8,
invalid JSON, a non-object, or invalid known fields. It never repairs or writes
the file. Other filesystem errors propagate. Missing known fields receive their
defaults. Unknown object keys, including nested keys, survive load and save;
compatible documents with a later positive version retain that version. The
store does not migrate future versions or interpret unknown fields.

`save_session` validates known fields and fills missing known fields before
writing. Invalid known fields raise `ValueError`; non-JSON values fail
serialization. Both failures happen before the existing file is replaced.
It writes a complete temporary file in the destination directory, flushes and
syncs it, closes it, then calls `os.replace`. A failure before replacement
leaves the previous document intact. An abruptly terminated process can leave
an unused temporary file. The store does not serialize concurrent updates:
each replacement is atomic and the last completed replacement wins. File sync
does not promise directory-entry durability after power loss.

`reset_session` atomically writes and returns the default document; it does not
stop a run or modify its history. Normal save/reset filesystem errors propagate.

## Guide size

The live `guide` JSON block may include `size`:

```json
{"question": "Who uses it?", "options": ["My team"], "checklist": [], "size": "MeDiUm"}
```

After trimming whitespace and ignoring case, `small`, `medium`, and `large`
become their lowercase forms. Any other value, including `null` and non-strings,
becomes `None` (`null` in JSON) without failing the live turn. When `size` is
absent, the parsed guide retains exactly its original three fields; use
`guide.get("size")` to read the missing value as `None`. Offline and RFC-derived
guides likewise omit it. Existing `question`, `options`, and `checklist`
behavior is unchanged.

## Workflow recommendation interface

`src/vibebaton/workflow_recommend.py` defines these stdlib types:

```python
WorkflowLineup = {"roles": dict[str, str], "model_overrides": dict[str, str]}
ProviderReadiness(provider_id: str, kind: Literal["cli", "http"],
                  provider_ready: bool, credential_ready: bool)
ReadinessSnapshot(providers: tuple[ProviderReadiness, ...],
                  default_lineup: WorkflowLineup | None = None)
WorkflowRecommendation(mode: WorkflowMode, preset: str | None,
                       lineup: WorkflowLineup | None, size: ProjectSize | None,
                       reason_code: str, explanation_key: str, fallback: bool)
recommend_workflow(size: ProjectSize | None, readiness: ReadinessSnapshot, *,
                   previous_lineup: WorkflowLineup | None = None) -> WorkflowRecommendation
```

`ProjectSize` is `"small" | "medium" | "large"`; `WorkflowMode` is
`"interactive" | "overnight" | "panel"`. `default_lineup` can carry the
host-derived lineup from the existing CLI scan. `previous_lineup` carries the
prior role assignments and model overrides for consideration, without
modifying the supplied value. `provider_ready` records provider availability;
`credential_ready` records whether required authentication is available and is
true when no separate credential is required. A usable provider has both flags
true. The snapshot contains statuses and IDs, never credential values.

The recommendation contains an API run mode, preset ID, role/model lineup,
normalized input size, machine-readable reason code, UI translation key, and
whether a readiness-driven fallback was used. It also includes `size_changed`,
`explanation_codes`, `substitutions`, and `missing_panelists`. `lineup` can be
`null` when no selection is available; a missing lineup is not launch-ready.
`preset` is always `null`: presets were only ever recorded in the run log and
never changed how a Guided run works. The field remains for compatibility.

`recommend_workflow` also takes an optional keyword `size_basis`
(`"model"` or `"estimated"`). Teams follow the size and only use ready providers:

- `previous_lineup` flagged `customized: true` and still ready is kept in full
  (`custom_lineup_kept`).
- small: a lean team. Planning and review roles (L0/L1) keep the setup step's
  picks; execution roles (L2/L3) get the value model at an effort no higher than
  `medium` (`small_eco`).
- medium: the previous (setup) team when it is still ready, else the setup
  step's tiered default from the model catalog (`medium_relay`).
- large: the same team; `panel` only when the Synthesizer and every panelist are
  ready (`large_panel`), otherwise `overnight` (`large_relay`) with the blocking
  codes. A partly ready panel adds `panelist_not_ready` and lists the unready
  providers in `missing_panelists`. Launch preflight (`validate_launch_selection`)
  still accepts a panel with at least one ready panelist, because the engine
  skips specialists that fail.

`explanation_codes` are ordered: the size and its basis (`size_from_model`,
`size_estimated`, or `size_defaulted_to_medium` when a direct caller passes no
size), then the arrangement (always present, equal to `reason_code`), then notes
such as panel blockers, `eco_model_unavailable`, `provider_substituted`,
`lineup_unavailable` or `no_ready_provider`. `fallback` is true when any note is
present.

`estimate_project_size(rfc_markdown, *, repo_is_empty)` is the deterministic
size used when the live guide gives none: six or more Goals bullets or
Architecture & Deliverables bullets is large; at most two of each in a folder
that already has files is small; everything else (including an empty folder or a
draft without Goals) is medium.

## Guided HTTP contract

These routes use the server's currently selected workspace. A stored
`workspace_path` is session data and does not switch the server workspace.

| Method and route | Request | Success |
| --- | --- | --- |
| `GET /api/guided/session` | None. | `200 {"session": <session document>}`; missing or corrupt document returns defaults. |
| `PUT /api/guided/session` | `{"session": <partial session object>}`. | `200 {"session": <normalized saved document>}`. |
| `POST /api/guided/session/reset` | `{}`. | `200 {"session": <default document>}`. |
| `GET /api/guided/l0-models` | None. | `200 {"models": [{"provider", "model", "effort", "spec", "label"}], "auto_selected": string \| null}`. |
| `GET /api/scene-mode` | None. | `200 {"state", "customized", "eligible", "usable_models", "families", "min_models", "min_families", "recommended", "table", "adjustments", "options"}`. |
| `PUT /api/scene-mode` | `{"state": "on" \| "off", "table"?: object \| null}`. | `200` with the same shape as `GET /api/scene-mode`. |

Session writes recursively merge object fields; arrays replace their previous
values. Within `workflow.lineup.roles` and `model_overrides`, entries merge,
an entry with `null` removes that entry, and `{}` clears the map. Unknown fields survive.
The merged document, including JSON formatting, must fit in 2 MiB of UTF-8.
Invalid or oversized writes return `400 {"error": string}` and leave the stored
document unchanged. If a previously saved document already exceeds the limit,
Studio reports a session I/O error until the file is recovered or explicitly reset.
Once an online draft exists, a partial write cannot clear its flag
or replace the draft with an empty string; reset explicitly discards it.
Session I/O failures return `500` with `code: "SESSION_IO_ERROR"`. Within one
server process, updates to a workspace are serialized even across server
instances. Separate processes use atomic last-writer-wins replacement; clients
must reconcile stale writes across processes.

L0 options use the local model catalog and a fresh provider/credential scan.
`auto_selected` is the strongest catalogued ready L0 choice in
`provider:model@effort` form, or `null`. Readiness indicates local configuration
and authentication, not current remote quota or connectivity. Unregistered CLI
providers use the existing bounded provider probe; registered providers still
require their matching registry driver and its authentication check. For an
unregistered CLI the generic probe checks executable availability; the server
cannot infer authentication requirements that the provider does not declare.
For this route, `build_readiness_snapshot` supplies the authoritative readiness
snapshot for both the options and `auto_select_l0_model`; the latter selects
from that snapshot and the catalog without a second host scan.

### Brainstorm

`POST /api/brainstorm/chat` retains the existing request and response fields.
It accepts these additional optional request fields:

```json
{
  "requested_l0_model": "codex_sub:gpt-6.2-astra@xhigh",
  "latest_rfc_draft": "# An edited RFC...",
  "revision_context": {
    "prior_rfc": "# The prior RFC...",
    "requested_changes": "Add a health check.",
    "failure_context": "The old check failed."
  },
  "previous_lineup": {"roles": {}, "model_overrides": {}}
}
```

`revision` is an alias for `revision_context`; a top-level `failure_context`
requires a revision and overrides its nested value. The explicit requested
model takes precedence over the L0 entry in `model_overrides`. If neither is
supplied, a saved `selected_l0_model` is reused. `latest_rfc_draft` supplies an
edited draft; omitting it uses the saved draft. The full `messages` conversation
must still end with a user message.

Every completed turn saves the draft, conversation, checklist, selected L0
model when supplied, and online-draft flag, and sets the stage to `blueprint`
unless the session has advanced to a newer stage during the turn.
The model call and readiness scan do not hold the session lock. Unrelated
session changes made during the call are preserved, including a newer model
selection and a newer run stage. Before committing a completed turn and after a
successful readiness scan, the server checks whether the brainstorm content
changed or the session was reset. A stale turn returns `409` with
`code: "BRAINSTORM_SESSION_CHANGED"`; reload the session before retrying. A
reset invalidates in-flight turns in the same server process, including turns
started from an empty session. Separate processes retain the atomic
last-writer-wins behavior described above.
After an online draft, a failed live turn or explicit offline turn returns the
preserved draft with `error`, `retryable: true`, and `responding_model: null`.
Successful live turns report `requested_model` and the actual
`responding_model`; a legacy runner can return `null` for the latter. The
configured role model includes its `@effort` suffix when one was configured;
no suffix is invented when it was omitted. The
optional `guide.size` follows the parsing rule above. When
`blueprint.ready_to_launch` is true, the response includes `recommendation`
from a fresh readiness snapshot (built with the same model catalog as the setup
step). Its size is `guide.size` when given (`size_from_model`), otherwise
`estimate_project_size` of the returned draft, where a folder holding only
`.git`, `.baton`, `.gitignore`, `.gitattributes`, README or LICENSE files counts
as empty (`size_estimated`). Without a `previous_lineup` in the request it
starts from a customized `workflow.lineup`, else `workflow.guided_selected_lineup`,
else a non-empty `workflow.lineup`. It is advisory and does not overwrite the
session's workflow selection. A failed readiness scan returns `500` with
`code: "READINESS_UNAVAILABLE"`; the completed turn is already saved. Legacy
offline responses retain their existing shape until a recommendation is ready.
`POST /api/brainstorm/confirm` retains its existing contract.

### Scene mode settings

`GET /api/scene-mode` and `PUT /api/scene-mode` manage per-device task routing
stored under `scene_mode` in `studio_settings.json` next to the server's
`credentials_path`:

```json
{
  "state": "unset",
  "customized": false,
  "eligible": true,
  "usable_models": 13,
  "families": 4,
  "min_models": 4,
  "min_families": 2,
  "recommended": {"table": {}, "sources": {}, "ranking_as_of": "2026-12-09"},
  "table": {},
  "adjustments": [{"scene": "frontend_core", "slot": "review", "before": "...", "after": "", "reason": "provider_not_ready"}],
  "options": [{"provider": "claude_sub", "model": "claude-opus-5-5", "label": "Claude Opus 5.5", "family": "claude", "efforts": ["low", "medium", "high", "xhigh", "max"], "default_effort": "medium"}]
}
```

- `customized` is `true` when a custom `table` is stored (`table` is not `null`).
- `table` is the effective table for the next launch: `normalize_scene_table` of
  the saved table (with its `adjustments`) when customized, otherwise
  `recommended.table` with `adjustments: []`.
- `PUT /api/scene-mode` checks readiness first (propagating
  `READINESS_UNAVAILABLE` without saving), validates `state` (`"on"` or `"off"`)
  and optional `table` (`400` on invalid input, `500` on save I/O error), and
  returns the `GET` response built from the same readiness snapshot. Omitting
  `table` preserves any saved custom table; `"table": null` clears the custom
  table so routing follows `recommended.table` (`customized: false`).

### Model upgrades (Phase 31)

Studio determines first use when getLineupProfiles() succeeds with last_used
equal to null and the current session has yet to accept a recommendation.
A failed read, manual customization or pending launch replay leaves launch
unblocked. Acceptance waits for last_used to save. This UI check adds no
server gate, guided.m3 top-level key, SQLite table or baton.toml syntax.

The following types use the launch WorkflowLineup and SceneTable above.

```ts
type UpgradeQuery = {
  lineup: { roles: Record<string, string>, model_overrides: Record<string, string> }
  panelists?: { id: string, provider: string, model: string }[]
  scenes?: SceneTable
}
type UpgradePrice = {
  input_per_1m: number
  output_per_1m: number
  cached_input_per_1m: number
}
type UpgradeSlot = {
  kind: "role" | "panelist" | "scene" | "fallback"
  id: string
  from_spec: string
  to_spec: string
}
type ModelUpgrade = {
  fingerprint: string
  provider: string
  from_model: string
  to_model: string
  from_label: string
  to_label: string
  availability: "provider_list" | "feed"
  price_from: UpgradePrice | null
  price_to: UpgradePrice | null
  slots: UpgradeSlot[]
}
type UpgradeReply = { upgrades: ModelUpgrade[], refreshing: boolean }
type Selection = { fingerprints: string[] }
type ProjectSelection = Selection & { expected_workspace: { path: string, generation: number } }
type ProjectResult = { changed: string[], skipped?: string }
```

All three new POST routes use the same authentication, origin and remote
access policy as role edits and catalog sync. They stay outside
`_LOCAL_DESKTOP_ONLY_HANDLERS`. Success returns HTTP 200 JSON. Use the existing
error envelope for malformed input (400), stale workspace (409
`WORKSPACE_CHANGED`) and write failure (500).

**POST /api/models/upgrades** accepts UpgradeQuery and returns UpgradeReply.
Apply launch validation, including complete role assignments and provider
agreement. Inspect effective role specs (including defaults for missing
overrides), supplied seats and scene entries, plus project TOML fallbacks.
Skip project fallbacks for example or non-TOML configurations. Read the
cached catalog without starting or waiting for a refresh.

| kind | id | Example |
| --- | --- | --- |
| role | Role key | `bulk_worker` |
| panelist | Launch seat id, independent of display order | `ux_copy` |
| scene | `<scene_id>:<review\|execute>:<index>` | `backend_core:review:2` |
| fallback | `<role>:<index>` | `bulk_worker:1` |

Indexes are zero-based in the original arrays, before filtering or scene
deduplication. Two identical cells produce two slots. Match by
(kind, id) and check from_spec before applying. Preserve the exact input
string in from_spec and its provider-prefix convention in to_spec.
For example, `codex_sub:gpt-6.2-sol@max+fast` becomes
`codex_sub:gpt-6.3-sol@medium` in the M1 fixture. Each position normalizes
effort and speed independently through normalize_spec.

Query, doctor and run creation pass one model_catalog.UpgradeUse per position
to model_upgrades(uses, models). It groups by
`model-upgrade:<provider>:<from_model>-><to_model>`, sorted by fingerprint,
then slots by kind, id and from_spec in lexical order. Labels come from the
catalog. provider_list means the target lists this provider in provider_listed.
Show feed as locally unverified. For each visible transition, the query calls
pricing.resolve_model_pricing for each endpoint using that provider's rates
and the workspace pricing settings. Rates are in USD per million tokens.
Each unavailable side is null. Doctor scans project primaries and
fallbacks. Run creation checks actual selections and project fallbacks using
only cached data and emits one model_upgrade_available event when any
undismissed suggestions remain. These checks never change a selection.

**POST /api/models/upgrades/dismiss** accepts Selection and returns
`{"ok":true}`. Under config_lock merge unique fingerprints into
studio_settings.json's dismissed_model_upgrades, retaining the newest 200
and preserving unrelated settings. Query and run events exclude exact
dismissals. A newer target has a different fingerprint. “Skip this time”
lives in Studio memory only.

**POST /api/config/role-models** accepts ProjectSelection and returns
ProjectResult. Under config_lock check the workspace and match selected
fingerprints against current project primaries and fallbacks using the
cached successors. Return distinct applied fingerprints in changed. If any
selected fingerprint is stale or already applied, return 400 and leave the
file intact. For example or non-TOML projects
return `{"changed":[],"skipped":"..."}` with a reason and create no file.
Edit only matching model strings in one atomic write, preserving comments
and replacing inline fallback arrays as a unit. Compare tomllib parses
before and after against the intended edits. Reject unsupported fallback
arrays of tables or structural drift with 400 and leave the file intact.

Apply selected changes in order and stop on the first failure.

1. Filter selected upgrades with `upgrade.slots.some(slot => slot.kind === "fallback")`.
   Submit only those fingerprints to the project endpoint. Skip this request
   when the filtered list is empty. For example, selecting a Sol fallback
   and a Claude panelist-only upgrade sends just the Sol fingerprint.
   Keep both upgrades selected for the remaining steps. Report any skip reason.
2. For selected scene cells in a saved custom table, PUT /api/scene-mode
   with the current state and edited table. Keep recommended tables in memory.
3. Update session roles, seats and scenes, preserve customized, dispatch
   lineupChanged for seat changes and recompute confirmation. Leave named
   profiles intact. Earlier successful writes stand. Reopen confirmation
   to query remaining positions. Skip upgrade UI entirely during replay.

**POST /api/models/catalog/sync** accepts `{"background":true}` and immediately
returns `{ok:true, started:boolean}`. Omitted or false background retains
foreground force and response semantics. Refresh expired public data with a
full sync, otherwise probe locally when local_refreshed_at is missing or
older than cli_scan_cache_minutes (default 10, zero allowed). Record local
completion in both modes. Fresh data, a busy refresh or
VIBEBATON_DISABLE_MODEL_SYNC=1 yields started=false.

GET /api/models/catalog adds `cache.refreshing: boolean`. It reports the same
active refresh as UpgradeReply.refreshing, independent of which caller
started it. Daily and foreground sync wait for the shared refresh lock.
Forced tool scans skip a busy local refresh. Keep catalog reads available
during probes and merge local results into the latest cache under _CACHE_LOCK.
Studio requests background sync on page load and confirmation open. If the
query reports refreshing, poll the catalog until false and query once more
without initiating another sync.

The canvas reads the cached model catalog when loading presets through
`GET /api/presets` and `GET /api/presets/{id}`. Graph simulation, CLI and
MCP preset validation use the shipped defaults.

### Launch and lineage

`POST /api/runs/start` accepts optional `lineup`, `preset`, and `scenes` fields in addition
to the existing launch fields. A `lineup` contains a complete `roles` map and a
`model_overrides` map in the format above. Overrides must name the same provider
as their role. A structured `lineup` cannot be combined with the older
`role_providers` or `model_overrides` request fields. Passing `scenes` without a
`lineup` returns `400` (`scenes requires a lineup`), and a malformed scene table
returns `400`. When `scenes` (`{<scene_id>: {"review": [spec...], "execute": [spec...]}}`
 across the six scene IDs, where each `spec` is `provider:model@effort` with
optional `+fast` or `provider:model`) is supplied with `lineup`, the server
normalizes it against a fresh readiness snapshot after preflight (dropped or
effort-adjusted specs are not errors) and records
`"scenes": {"version": 1, "table": <normalized>}` in the
`guided_launch_selection` event payload whenever at least one slot remains
non-empty (omitting the `scenes` key when every slot is empty or when `scenes`
was not sent). The server never reads saved scene-mode settings at launch: the
client sends the table to use. The server resolves and
pins the selected models, validates the lineup against fresh readiness, and
stores the effective selection, mode, preset, launch key and active run in the
session. Repeated requests with the same `launch_request_id` return the existing
run and do not start another daemon or replace a newer session stage.

Every `panel` launch checks the actual configured Synthesizer and panelists
before creating an RFC snapshot, run, or daemon. A rejection returns
`409 {"error": string, "code": "LAUNCH_PREFLIGHT", "codes": [string],
"fallback": <recommendation>}`; the fallback mode is `overnight`. A missing
Synthesizer credential includes `synthesizer_credentials_missing` in `codes`.
Legacy launches without a structured lineup retain their existing role
handling; panel preflight still applies.

A revision created by `finalize` or `request-changes` inherits its parent run's
captured explicit lineup, mode, and `guided_launch_selection.scenes` snapshot
(when present), revalidates the lineup, and records the child as
the active run at stage `build`. For an older run without a captured lineup,
recorded model overrides are resolved against current configuration and
revalidated. A run with no recorded overrides inherits its mode and defaults;
unrecorded historical defaults cannot be revalidated as a historical lineup.
Successful rollback and approval set the active run's stage to `signoff`;
successful stop-and-replan sets it to `blueprint`. A failed action does not
advance the session. A session write failure after a run starts returns `500`
with its `run_id`; retry a keyed launch with the same key to restore the session.
For a revision, inspect the returned child `run_id` before taking another action.
A revision note may end with a `## Line annotations` block compiled from the
sign-off page's line annotations, in which each note's own words sit in a `text`
fence and each note's heading starts with `Note on`; it reaches the child run's
`revisions.md` and RFC like the rest of the note.

### Failure handoff and retry

These routes act on a `FAILED` run in the server's selected workspace. An
unknown run returns `404`. Conflicts return `409 {"error": string, "code": string}`;
`WORKTREE_DIRTY` also carries `dirty_files`.

| Method and route | Request | Success |
| --- | --- | --- |
| `GET /api/runs/{id}/handoff` | None. | `200 {"run_id", "handoff": <handoff object> \| null, "failed_models": [string], "retry_models": [option]}`. |
| `POST /api/runs/{id}/handoff` | `{"action": "prepare" \| "return", "note"?: string, "idempotency_key"?: string}`. | `prepare`: `200 {"run_id", "handoff": <handoff object>}`. `return`: `200 {"run_id", "status": "RUNNING", "milestone_id", "handoff_sha", "retried_tasks", "daemon_pid", "applied"}`. |
| `POST /api/runs/{id}/retry` | Existing optional fields plus `"retry_model"?: string`. | Unchanged: `200 {"run_id", "status": "RUNNING", "retried_tasks", "daemon_pid", "applied"?}`; `applied.retry_model` echoes an accepted override. |

The handoff object describes the run's first failed milestone and always has
these 13 keys. It is `null` when the run is not `FAILED`, belongs to another
repository, or has no failed milestone whose branch still exists. Reading it
never creates, prunes, or removes a worktree.

| Key | Meaning |
| --- | --- |
| `milestone_id` | The failed milestone. |
| `branch_name` | The milestone branch checked out in the takeover worktree. |
| `worktree_path` | Absolute takeover worktree path: `<worktree_root>/<last 6 characters of the run ID>/takeover-<lowercased milestone ID>`, or the path recorded by an earlier preparation. |
| `worktree_exists` | Boolean: the path is a registered linked worktree and a directory. |
| `baseline_sha` | Branch head recorded by the first `handoff_worktree_prepared` event of this failure, or the current head when none exists. |
| `head_sha` | Current head of the milestone branch. |
| `ahead_commits` | Commits made since `baseline_sha` (at least `1` after an amend or rebase replaced the baseline); `0` when unchanged or when the base is invalid. |
| `dirty` | Boolean: the takeover worktree has uncommitted changes. |
| `dirty_files` | Paths with uncommitted changes, including untracked files. |
| `valid_base` | Boolean: the branch descends from the run's development branch and, when the worktree exists, it is on that branch at `head_sha` and is not owned by another run. |
| `can_return` | Boolean: not `dirty`, `head_sha` differs from `baseline_sha`, `valid_base`, and the worktree is not locked. |
| `failed_task_ids` | IDs of the milestone's `FAILED` tasks. |
| `pending_task_ids` | IDs of the milestone's `PENDING` tasks. |

`failed_models` is the sorted list of `provider:model` strings that ran the
failed work in the current failure. `retry_models` lists ready targets as
`{"provider", "model", "label", "family", "efforts", "default_effort"}`. When
the failure involves a failed task or milestone, HTTP providers are omitted
because the retry must edit files in a worktree; a planning failure keeps them.

`action: "prepare"` checks out the failed milestone branch in the takeover
worktree, or reuses the existing checkout, and returns the handoff object. The
first preparation in a failure, or one that recreates a missing checkout,
writes `handoff_worktree_prepared`; later calls keep the recorded
`baseline_sha`. The engine also prepares the worktree automatically when a run
fails after planning. Conflicts: `RUN_NOT_FAILED`; `HANDOFF_UNAVAILABLE` (no
failed milestone branch, an invalid worktree root, a redirected or non-empty
takeover path, or a worktree owned by another run); `INVALID_HANDOFF_BASE`
(the registered worktree is not on the milestone branch or cannot be verified).

`action: "return"` hands the committed work back. The checks run in this
order; each failure returns `409` and changes nothing:

| Code | Condition |
| --- | --- |
| `RUN_NOT_FAILED` | The run is not `FAILED`. |
| `RUN_BUSY` | Another run in the repository is active, or this run is stopping, has an executor, has open human decisions, has a pending legacy milestone signoff, or has a pending background approval. |
| `HANDOFF_UNAVAILABLE` | No failed milestone is available for handoff. |
| `WORKTREE_DIRTY` | The takeover worktree has uncommitted changes; `dirty_files` lists them. |
| `INVALID_HANDOFF_BASE` | `valid_base` is false, or the milestone branch moved to a different commit or disappeared during return. Refresh `GET /api/runs/{id}/handoff` before trying again. |
| `NO_HANDOFF_COMMIT` | The milestone branch points to `baseline_sha` at inspection or when the server rechecks the ref. Commit the changes before returning. |

A run whose branch no longer matches its record returns the existing branch
conflict. The SQLite write transaction rechecks resume admission. The server
then verifies and locks the milestone ref at the inspected `head_sha` before
releasing the clean takeover worktree. If the ref moved, the server preserves
the checkout and failed state. The ref stays locked through the transaction
commit. The transaction marks the milestone's `FAILED` tasks `PASSED`, returns
failed milestones to `PENDING`, sets the run to `RUNNING`, and writes `manual_handoff_returned`,
`failure_retried` with `mode: "handoff"`, and `run_resumed` in that order.
After the transaction commits, the server starts a daemon. The daemon
resumes from the remaining pending tasks, the automatic gates, and the
milestone review, then runs the later milestones. `applied` is
`{"handoff_sha", "note"}`, where `note` is the trimmed note or `null`. An
unknown body key, another `action`, a `note` longer than the retry note limit,
or an invalid `idempotency_key` returns `400`.

Repeating `return` with the same `idempotency_key` replays the original
handoff without changing the run:
`200 {"run_id", "status", "retried_tasks", "applied", "replayed": true}`.
Reusing a `/retry` key for a handoff return, or a handoff key on `/retry`,
returns `400`.

For example, if the milestone branch is reset to `baseline_sha` while
processing `{"action":"return","idempotency_key":"return-m1"}`, the server
responds with `409` and this body. After making a new commit, the caller can
refresh the handoff status and resubmit with the same key.

```json
{
  "code": "NO_HANDOFF_COMMIT",
  "error": "Commit your changes in the takeover worktree before returning it"
}
```

`retry_model` on `POST /api/runs/{id}/retry` selects a model for this retry
only, in the form `provider:model[@effort[+speed]]`, for example
`codex:gpt-5@high+fast`. It applies to the failed tasks' executor, to a failed
milestone's fix executor (`critical_executor`) when no task failed, or to the planner when no task or
milestone failed. It does not change the lineup or later retries.

| Status | Condition |
| --- | --- |
| `400` | `retry_model` is not a string of that form (including `null`, whitespace inside, or more than 256 characters), names an unconfigured provider, or names an HTTP provider when a failed task or milestone needs worktree edits. |
| `409 RUN_NOT_FAILED` | The run is no longer `FAILED` when the request is admitted. |
| `409 PROVIDER_NOT_READY` | The configured provider fails the readiness scan performed for this POST. GET may use a cached scan to list options. |
| `409 WORKTREE_DIRTY` | A takeover worktree of the run has uncommitted changes. Every `/retry` performs a preflight before `RUN_NOT_FAILED` and another check at worktree removal. |
| `409 RUN_BUSY` | The run is blocked by the same resume admission checks as handoff return. |

After admission and option validation, `/retry` releases clean takeover
worktrees within the SQLite write transaction and keeps their milestone
branches. The transaction resets failed work, sets the run to `RUNNING`, and
writes `failure_retried` and `run_resumed`. The daemon starts after commit. A
rejected `/retry` with `RUN_BUSY`, `PROVIDER_NOT_READY`, or `WORKTREE_DIRTY`
preserves the failed run, its tasks and milestones, and the takeover
worktree. A successful stop-and-replan also removes takeover worktrees and
keeps their milestone branches.

For a failed task `T1` and a ready configured `codex_sub` provider, send
`POST /api/runs/run-example/retry` with the following JSON body.

```json
{"retry_model": "codex_sub:gpt-6.2-sol@high", "idempotency_key": "retry-t1-codex"}
```

The first successful request returns HTTP 200.

```json
{
  "run_id": "run-example",
  "status": "RUNNING",
  "retried_tasks": ["T1"],
  "daemon_pid": 4242,
  "applied": {
    "scope_extension_event_id": null,
    "gate_timeout_event_id": null,
    "note": null,
    "retry_model": "codex_sub:gpt-6.2-sol@high"
  }
}
```

### Sign-off diff

`GET /api/runs/{id}/diff` returns a run's code changes for the sign-off page.
It is the two-dot tree difference between the run's `start_sha` and
`result_sha`, whatever the run status; a revision's `start_sha` is its
parent's `result_sha`, so a revision shows its own increment. The route only
reads Git objects, the state store and the run's review artifacts: it creates
or removes no worktree, changes no ref, writes no event, run row, task,
milestone or run file. It reads the run without reaping a dead executor's
lock, which would otherwise pause the run, reset its tasks and write an
`executor_recovered` event. An unknown run returns `404`.

| Query | Success |
| --- | --- |
| None. | `200 {"run_id", "base_sha", "head_sha", "totals": {"files", "additions", "deletions"}, "milestones": [<milestone>], "files": [<file>]}`. `files` is empty when both commits have the same tree. |
| `file=<path>` | The same shape with only that file and its complete hunks; `totals` and `milestones` still cover the whole run. A `file` that is not exactly one of the changed paths (including an empty value or a different letter case), or more than one `file`, returns `400`. |

`milestones` maps the run's milestones to their tasks for the by-task view: a
milestone has `id`, `title` and `tasks`, a list of `{"id", "title"}`.
Milestones follow plan order and tasks follow the state store's order under
their own milestone; a milestone without tasks has `tasks: []`.

A file has `path`, `status` (`added`, `modified` or `deleted`; a rename is a
deletion and an addition), `binary`, `additions`, `deletions`, `priority`,
`reasons`, `task_ids`, `milestone_ids`, `hunks`, `deferred` and `truncated`. A
hunk has `old_start`, `old_lines`, `new_start`, `new_lines`, `header` and
`lines`; a line has `type` (`context`, `add` or `del`), `old` and `new` line
numbers (`null` on the side it does not exist), `text`, and `"clipped": true`
when the text was cut. A binary file has `hunks: null` and zero counts; a
change without hunks has `hunks: []`, and so does a file with no changed lines
(`0 0` in `--numstat`), whose patch is never read. A type change (a file
becoming a symbolic link, or back) keeps the deleted and the added lines.

`reasons` lists the file's marks, then its category: `review_flagged`
(`source: "task" | "milestone"`, `id`; a blocking issue of a stored or raw
review verdict names the file), `reworked` (`task_id`, or `milestone_id` and
`round` for a remediation commit on a milestone branch that still exists) and
`core_task` (`task_id` of a critical task, production code only), followed by
`docs`, `test`, or `routine` for production code without marks. `priority` is
1 for `review_flagged`, 2 for `reworked`, 3 for `core_task`, 4 for tests and
production code, and 5 for documents and generated files. Files are sorted by
priority, then by changed lines (most first), then by path. `task_ids` follow
`task_changes` events in first-seen order; `milestone_ids` follow plan order.

| Size limit | Value | Effect |
| --- | --- | --- |
| Changed lines of one file (`--numstat` additions plus deletions) | 800 | The default response has `hunks: null` and `deferred: true` for the file. |
| Changed lines of the files inlined in the default response, in sorted order | 6,000 | The file that would pass the total and every later file are `deferred`. |
| Files whose patch the default response reads, in sorted order | 200 | The next file that needs a patch and every later file are `deferred`, as with the line total. A binary file or a file with no changed lines needs no patch and takes no slot. |
| Characters of one line | 2,000 | The text is cut and the line has `"clipped": true`. |
| Lines of a file loaded with `file` | 20,000 | Lines are cut at a line boundary and `truncated` is `true`; the last hunk header can count more lines than are returned. |
| Bytes of one raw review artifact | 1,048,576 (1 MiB) | A larger artifact, or one that is not a regular file, is not read and flags no file. |

A reviewer's `file` is compared after turning backslashes into slashes and
dropping a leading `./` and a trailing `:<line>`. An absolute path loses the
prefix of the worktree its review ran in: the task's `worktree_path` for a task
review, `_ms_<milestone id in lower case>` beside the task worktrees for a
milestone review, or the repository root; the comparison ignores letter case on
Windows. An absolute path under none of these flags nothing.

When no diff is available the route returns
`409 {"error": string, "code": "DIFF_UNAVAILABLE", "reason": string}`. The
first matching reason applies:

| `reason` | Condition |
| --- | --- |
| `legacy_run` | The run has no `start_sha`. |
| `no_result` | The run has no `result_sha`. |
| `commits_missing` | The start or result commit is not in the repository, or the repository directory no longer exists. |

Any other Git failure returns `409 {"error": string, "code": "GIT_ERROR"}`.

### Node models

A person can choose the model of one task that has not started, or of one
milestone that has not settled, while the run goes on. A task has an execute
model and a per-task review model; a milestone has a review model and a fix
model. A choice is written as `provider:model[@effort[+speed]]`; `null` keeps
the default.

| Method and route | Request | Success |
| --- | --- | --- |
| `GET /api/runs/{id}/node-models` | None. | `200 {"run_id", "editable", "tasks": [<task>], "milestones": [<milestone>], "options": {"execute": [option], "review": [option]}}`. |
| `PUT /api/runs/{id}/node-models` | One node's complete choice: `{"node_kind": "task", "target_id", "execute_model", "review_model"}` or `{"node_kind": "milestone", "target_id", "review_model", "fix_model"}`, plus an optional `expected_workspace`. | `200` with the `GET` body after the write. |

A task is `{"id", "title", "milestone_id", "status", "editable",
"execute_model", "review_model"}`; a milestone is `{"id", "title", "status",
"editable", "review_model", "fix_model"}`. The model keys hold the current
choice or `null`; the routes do not compute which model a node would use
without one. Tasks follow the state store's order and milestones plan order;
both lists are empty while the run is still planning. An option has the shape
of a `retry_models` option. `options.review` lists the ready targets from the
cached readiness scan; `options.execute`, used for execute and fix models,
leaves out HTTP providers. `GET` only reads: it writes no event and changes no
run, task, milestone or executor lock, and it reads the run without reaping a
dead executor's lock. An unknown run returns `404` for both methods.

The run-level `editable` is false when the run is `COMPLETED` or
`SUPERSEDED`, and then every node's `editable` is false too. Otherwise a task
is editable while it is `PENDING`, including a task returned to `PENDING` by a
retry, a resume or an approval; a milestone is editable until it is `PASSED`,
`FAILED` or `SKIPPED`. A `PUT` checks these conditions and appends its event
in one SQLite transaction. Dispatch moves a task from `PENDING` to `RUNNING` in
its own transaction before the engine reads the events, so a `200` for a task
is always read by the task's next execution and a write after dispatch is
refused. A milestone choice applies from the next review or fix; a call already
running is not affected. A task left `RUNNING` by a crashed daemon becomes
editable only after the existing recovery returns it to `PENDING`.

`PUT` checks run in this order, and a rejected request writes no event. The
order assumes `expected_workspace` is in the body; one sent as
`?expected_workspace=` in the query is checked before the body is read, so its
`409 WORKSPACE_CHANGED` comes before any body-shape `400`.

| Status | Condition |
| --- | --- |
| `400 invalid_request` | The body is not an object, `node_kind` is not `task` or `milestone`, `target_id` is not a non-empty string, a model key of that kind is missing or is neither a string nor `null`, another key is present, or `expected_workspace` is malformed. |
| `409 WORKSPACE_CHANGED` | `expected_workspace` names another workspace. |
| `404` | The run is unknown. |
| `400 invalid_model` | A model is not of the form above, has whitespace, or is longer than 256 characters. |
| `400 unknown_provider` | A model names a provider that is not configured. |
| `400 http_provider_cannot_edit` | An execute or fix model names an HTTP provider. A review model may. |
| `409 PROVIDER_NOT_READY` | A model's provider is configured but not ready in the cached scan. |
| `400 invalid_model` | Without its effort and speed the model is not in the matching option list, its effort is not in that option's `efforts`, or its `+speed` is malformed or the provider's command template has no `{speed}`. |
| `409 RUN_STALE` / `409 RUN_SUPERSEDED` | The run is `COMPLETED` or `SUPERSEDED`. `FAILED`, `PAUSED` and `WAITING_HUMAN` runs accept writes. |
| `404` | The node does not exist in the run. |
| `409 NODE_NOT_EDITABLE` | The task is not `PENDING`, or the milestone has settled. |

Only a model that differs from the node's current choice is checked; an
unchanged one is kept as it is, even when its provider is no longer ready. One
readiness snapshot, from the cached scan, serves the checks and the response.
A write identical to the previous one is still appended.

Each accepted `PUT` appends `node_model_updated` with actor `human`. A task
event carries `task_id` and its `milestone_id`; a milestone event carries
`milestone_id` only. The payload is the node's complete choice, for example
`{"node_kind": "task", "target_id": "M3-T1", "execute_model":
"claude_sub:claude-opus-5-5@high", "review_model": null}`, and the latest event
of a node wins. The message names the chosen models, for example `M3-T1 execute
model set to claude_sub:claude-opus-5-5@high`, or reads `M2 models reset to
defaults` when both are `null`. The engine reads the choice when it starts the
node and ignores a choice whose provider has left the configuration; the
existing `task_allocated` and `role_invoked` events record what ran.

A task's execute model ranks below a failure retry's one-time `retry_model`
and above the scene table, the run lineup, the automatic step-up after
exhausted retries, the planner's pinned model and the `baton.toml` routing. It
applies to every attempt of the task, after a role escalation too, and no
automatic step-up is scheduled while it applies. The `task_allocated` reason
is `node model set by the user`. A per-task review model replaces the lineup
and scene reviewers of the planner's per-task review and of the scene review
of a core task; it never adds a review to a task that has none. A milestone's
review model is used by each later milestone review. Its fix model is used by
each later fix round, including the scope-deferral integration, unless the
latest retry chose a `retry_model` for the milestone.

#### Pause after planning

`POST /api/runs/start` accepts an optional boolean `pause_after_plan`; any
other type returns `400`. It needs no `lineup`. When `true` it is recorded in
the `guided_launch_selection` payload; `false` or an absent key records
nothing. A revision copies `pause_after_plan: true` from its parent's latest
`guided_launch_selection` payload, with or without a lineup.

Such a run stops once its plan is registered and the plan file is written,
before the first task, with a `plan_signoff` decision (no milestone or task)
whose prompt reads `The plan is ready: {m} milestones, {t} tasks. Adjust node
models if needed, then confirm to start.` A pre-supplied or lean-flow plan stops
the same way. Approving it through `/resolve` starts the run; rejecting it
pauses the run, and a later resume starts without asking again. The engine
opens at most one `plan_signoff` per run, and opens none when the run was
paused or asked to stop at that moment. `plan_signoff` is not an approval gate:
presets, saved policies, `require_human_approval_at` and same-kind approval do
not apply to it.

### Live output

While a provider CLI runs, the engine copies what the child process writes to
stdout into a file in the run directory, and a read-only route serves that
file from a byte offset as readable text. The copy does not take part in the
call: its result, usage, rate-limit classification and timeouts are the same
with and without it, and a file that cannot be opened or written only ends the
copy.

The file is `<run_dir>/live/<artifact_key>.log`, where `<run_dir>` is the run's
directory under the runtime root. Only calls dispatched for a role or a panel
seat have one; failure diagnosis, the assistant and brainstorm calls do not,
and neither does a call to an HTTP provider.

| Moment | What happens to the file |
| --- | --- |
| Before `role_invoked` is logged | A file left at the path by an earlier call with the same key is deleted, for every provider type. |
| After the child process has started | The file is created and opened for appending as a single-link regular file; a symbolic link is not followed. |
| Each stdout block | Appended unchanged and flushed. stderr is not written. Nothing is redacted: the bytes are those the call's artifact holds afterwards. |
| At 16 MiB | Writing stops; the call goes on. |
| After the child process is reaped | The file is closed, also after a timeout, a kill or a cancellation. |
| After `role_completed` | Deleted when the status is `ok`; kept for any other status, and when the call raised or was cancelled. |

`GET /api/runs/{id}/live-output` takes these query parameters:

| Parameter | Meaning |
| --- | --- |
| `target` | A task id or a milestone id. The call is the run's last `role_invoked` whose `task_id` equals it, or that has no `task_id` and whose `milestone_id` equals it. A milestone id therefore selects milestone-level calls (review, fix) only, never the calls of its tasks. |
| `call` | The integer id of one `role_invoked` event of the run. |
| `offset` | A non-negative integer byte offset; default `0`. |
| `raw` | `1` returns the lines as written instead of the readable text. |

Exactly one of `target` and `call` is required. Neither, both, an empty
`target`, a `call` that is not an integer, or an `offset` that is not a
non-negative integer returns `400`; an integer of more than 18 digits counts
as malformed. An unknown run and a `call` that names no `role_invoked` of the
run return `404`. A `target` with no call yet returns `200` with `"call":
null`.

```json
{
  "call": {"id": 412, "artifact_key": "M1-T1_exec_1", "role": "critical_executor",
           "model": "gpt-6.2-sol@high", "task_id": "M1-T1", "milestone_id": "M1",
           "started_at": 1797050000.0},
  "running": true,
  "available": true,
  "offset": 18233,
  "text": "...",
  "eof": true,
  "reset": false,
  "capped": false
}
```

| Key | Meaning |
| --- | --- |
| `call` | The selected call, or `null`. `role` and `model` are the event's actor split at its first colon; `started_at` is the event's `created_at`; `artifact_key`, `task_id` and `milestone_id` may be `null`. |
| `running` | True when the run is `PLANNING`, `RUNNING` or `WAITING_HUMAN`, the event has no paired `role_completed`, and no later `role_invoked` has the same actor, task and milestone. A cancelled call has no `role_completed`, so the last condition ends it. |
| `available` | False when there is nothing to read: the file is absent, is a symbolic link or has a second name, the event has no usable `artifact_key`, or a later `role_invoked` reused the key, so the file belongs to that call. |
| `offset` | The byte offset to send with the next request. |
| `text` | The text for the bytes between the request's offset and the returned one. |
| `eof` | True when the returned offset is the file's size at the time of the read. |
| `reset` | True when the request's offset was past the end of the file; the read then started at `0` and the client drops what it has shown. |
| `capped` | True when the file has reached 16 MiB, so later output was not recorded. |

With `"call": null` the other keys are `running: false, available: false,
offset: 0, text: "", eof: true, reset: false, capped: false`. When the call is
not available, `text` is empty, `offset` is the request's own, `eof` is true
and `reset` and `capped` are false; `running` is still reported as above. The
route only reads: it writes no event and no file, and it reads the run without
reaping a dead executor's lock.

One request reads at most 256 KiB and returns complete lines only. A partial
last line waits for the next request, unless the call is no longer running;
then it is returned too. A line longer than the window is not held in memory:
once its end is in the file, or the call has ended, the text is the single
line `[line longer than 256 KiB skipped]`. Each line is decoded as UTF-8 with
replacement characters and loses a trailing `\r`. With `raw=1` each line is
returned as it is, cut at 2,000 characters.

Otherwise each line becomes zero or more lines of text. A line that is not
JSON is shown, cut at 2,000 characters; JSON that is not an object shows
nothing. An object is matched against the tools in the order below, by the
listed values only. The markers `>`, `·`, `[done]`, `[error]`, `[failed]`,
`exit`, `edit` and `search` are fixed and not translated. A missing field, or
one of the wrong type, shows nothing.

| Tool | Recognised by | Shown |
| --- | --- | --- |
| AGY | Top-level `event` is `init`, `step_update` or `result`; the fields are in the object of the same name. | `step_update` with `step_type: "agent_response"` and a string `text_delta`: the delta as it is, with no line break, so the pieces of a reply join up; a line break follows the delta whose `state` is `DONE` when it does not already end with one. `step_update` with `step_type: "tool"` and `state: "ACTIVE"`: `> <tool_name> <tool_info.parameters as compact JSON, at most 160 characters>`. `result`: `[done]` when `status` is `SUCCESS`, else `[error] <status>`. |
| Codex | Top-level `type` is `thread.started`, `turn.started`, `turn.completed`, `turn.failed`, `item.started`, `item.updated`, `item.completed` or `error`. | `item.started` of a `command_execution`: `> <command, at most 300>`. `item.completed` by `item.type`: `agent_message` its `text`; `reasoning` `· <text, at most 300>`; `command_execution` `  exit <code>` when `exit_code` is a non-zero integer; `file_change` `> edit <the changes[].path values joined with ", ", at most 300>`; `mcp_tool_call` `> <server>.<tool>`; `web_search` `> search <query, at most 300>`; `error` `[error] <message, at most 500>`. `error`: `[error] <message, at most 500>`. `turn.failed`: `[failed]`. |
| Claude | Top-level `type` is `system`, `assistant`, `user`, `result` or `rate_limit_event`. | `assistant`: for each block of `message.content` in order, a `text` block's text, and for a `tool_use` block `> <name> <input as compact JSON, at most 160>`. `system` with `subtype: "task_summary"` and a non-empty string `detail`: `· <detail>`. `result`: `[error] <result, at most 500>` when `is_error` is true, else `[done]`. |
| Any other object | | The first of the top-level `text`, `message`, `content` and `delta` that is a string, cut at 2,000 characters. |

Every other event of a recognised tool shows nothing.

The run snapshot (`GET /api/runs/{id}`, `GET /api/runs/latest` and the
`snapshot` stream frame) carries a top-level `decision_blocking`: an object
keyed by the `decision_id` of each open decision, `{}` when none is open. The
items of `open_decisions` are unchanged. Each item of `GET /api/inbox` carries
`blocked`, always an object. Both hold the same counts, which say how much
unfinished work the decision or the item holds up:

```json
{"in_milestone": 3, "later_milestones": 2, "later_tasks": 7}
```

Unfinished means a status other than `PASSED` and `SKIPPED`; milestones are
ordered by `idx`. The target is the decision's or the item's `task_id` and
`milestone_id`. For an item with a task, `in_milestone` counts the
unfinished tasks of the task's own milestone that can be reached from it
along `depends_on`, in any number of steps and including the task itself;
dependencies on tasks of other milestones are ignored, as the scheduler
ignores them. For an item with a milestone and no task, it counts the
milestone's unfinished tasks. `later_milestones` and `later_tasks` count the
unfinished milestones after that milestone and their unfinished tasks. For an
item with neither, `in_milestone` is `0` and the two later counts cover every
unfinished milestone. An id that matches no row, or a run without a plan,
gives three zeros. The counts never change the order of the inbox.

#### Streaming output from Claude and AGY

Codex (`--json`), Claude (`--output-format stream-json --verbose`), and AGY (`--output-format stream-json`) all stream JSON events per line in the shipped default command templates, so their live output files update continuously while a call runs.

Three runner and engine safeguards make streaming safe for default templates:

- When a call exits non-zero, `cli_runner` filters benign stream telemetry and progress records (including Claude `rate_limit_event` with `"status": "allowed"` and `"user"` tool results) before matching `rate_limit_regex`, so only real rate-limit errors or unstructured error lines trigger cooldowns.
- stdout and stderr are retained in memory as bounded tail buffers of up to `MAX_CAPTURE_BYTES` (16 MiB), keeping the end of a long stream (including its final `result` and cumulative `usage` event) instead of truncating the tail.
- Failure excerpts extract structured end-of-stream error details via `CLIResult.failure_excerpt()` when `stderr` is empty, avoiding long initial `system/init` JSON records.

## Run events

Scene runs may write the three events below and may add two optional
`task_allocated` payload keys.

### `scene_domains_resolved`

Written once for a scene run after the plan is built and before the plan file
is written. Restoring from an existing plan file neither infers domains nor
writes this event.

| Field | Value |
| --- | --- |
| Actor | `engine` |
| Message | `Task domains: {b} backend, {f} frontend, {c} copy` |
| Payload | `{"tasks": {<task_id>: {"domain": "...", "source": "..."}}}` |

`b`, `f`, and `c` are the numbers of tasks in the backend, frontend, and copy
domains. Each task's `domain` is `backend`, `frontend`, or `copy`; `source`
records the first rule that applied: `planner` (the planner set the domain),
`paths` (the majority domain of `allowed_paths`), `text` (the majority domain
of single-line backticked paths in the task description), or `default`
(`backend` when none of the above applies).

### `scene_fallback`

Written when a scene target for a role is unavailable or a call to it does not
succeed, before trying the next target. The event carries `task_id` and
`milestone_id`.

| Field | Value |
| --- | --- |
| Actor | Role name. |
| Message | `{target} unavailable ({reason}); trying the next target for {role}` |
| Payload | `{"role": "...", "target": "...", "reason": "..."}` |

`reason` is `provider_missing` when the target names a provider that is not
configured, `cooldown` when the provider is cooling down (before or after
acquiring its slot), or the status returned by the call, such as
`rate_limited`, `auth_failed`, `error`, or `timeout`. After the scene targets
are exhausted, the role continues with the lineup and the lineup's own
fallbacks.

### `task_scene_review_unresolved`

Written when the per-task scene review of a core task leaves no usable
verdict. The task still merges and the milestone review decides. The event
carries `task_id` and `milestone_id`.

| Field | Value |
| --- | --- |
| Actor | The reviewer, or `engine` when no reviewer produced a verdict. |
| Message | `Scene review left open ({reason}); the milestone review decides` |
| Payload | `{"reason": "...", "verdict": ..., "summary": ..., "review_reject_count": 0}` |

`reason` is the first case that applies: `reviewer_unavailable` (no reviewer
could run, including sign-in expiry), `malformed_review` (the review output
was not valid JSON), `plan_amendment` (the verdict was `PLAN_AMENDMENT`), or
`rejects_exhausted` (the rework limit was reached and the verdict is still
`MINOR_FIX` or `MAJOR_REWORK`). `verdict` and `summary` are `null` when no
reviewer produced a verdict; otherwise they carry the verdict value (for
example `MINOR_FIX`) and its summary. `review_reject_count` is the number of
rework rounds already used.

### `task_allocated`

The message format is unchanged: `Allocated {task_id} to {provider}:{model}`.

| Payload key | Meaning |
| --- | --- |
| `task_id`, `provider`, `model`, `reason`, `budget_profile`, `pinned` | Existing keys; unchanged. |
| `scene` | Present only in scene runs: the scene ID, `<domain>_<tier>`, for example `frontend_bulk`. |
| `domain` | Present only in scene runs: `backend`, `frontend`, or `copy`. |

A run without a scene table keeps the existing payload and writes neither
`scene` nor `domain`.

None of `scene_domains_resolved`, `scene_fallback`, or
`task_scene_review_unresolved` counts as a human intervention: they are
written by the engine or a model role, and they never open a human decision.

Failure handoff and retry write the two events below and add two optional
`failure_retried` payload keys.

### `handoff_worktree_prepared`

Written when a takeover worktree is first prepared for a failure, or when a
missing checkout is recreated. The event carries `milestone_id`.

| Field | Value |
| --- | --- |
| Actor | `engine` for automatic preparation; `human` for `POST /api/runs/{id}/handoff` with `action: "prepare"`. |
| Message | `Prepared takeover worktree for {milestone_id} at {worktree_path}` |
| Payload | `{"milestone_id": "...", "branch_name": "...", "worktree_path": "...", "baseline_sha": "...", "failure_epoch": ...}` |

`baseline_sha` is the branch head at the first preparation in this failure and
stays the same on later preparations. `failure_epoch` identifies the failure.

### `manual_handoff_returned`

Written by a successful handoff return, immediately before its
`failure_retried` event. The event carries `milestone_id`.

| Field | Value |
| --- | --- |
| Actor | `human` |
| Message | `Handed back manual commit {short handoff_sha} on {branch_name}` |
| Payload | `{"milestone_id": "...", "branch_name": "...", "baseline_sha": "...", "handoff_sha": "...", "resolved_task_ids": [...], "note"?: "..."}` |

`resolved_task_ids` are the milestone's tasks that were `FAILED` and are now
`PASSED`. `note` is present only when a non-empty note was given.

### `failure_retried`

| Payload key | Meaning |
| --- | --- |
| `task_ids`, `milestone_ids`, `note`, `note_source`, `diagnosis_id`, `idempotency_key`, `source`, `applied`, and other existing keys | Existing keys; unchanged. |
| `mode` | `"handoff"` for a handoff return; absent for every other retry. A handoff event also carries `branch_name`, `baseline_sha`, and `handoff_sha`, and its message is `Resumed {milestone_id} after manual handoff ({short handoff_sha})`. |
| `retry_model` | Present only when `/retry` accepted a `retry_model`: the trimmed `provider:model[@effort[+speed]]` string, also copied to `applied.retry_model`. A handoff never carries it. |

A `handoff_worktree_prepared` event written by the engine is not a human
intervention and never opens a human decision.

## Worktree Presets & Guard Events

### `GET /api/workspace/worktree-presets`

Returns the active `[worktree]` configuration for the currently selected
workspace, auto-detected dependency/test-config candidates, missing configured
entries, and editable `.venv` warnings.

- Response `200`:
  `{"workspace": {"path": "...", "generation": N}, "config_path": "...", "explicit": bool, "shared_dirs": [...], "copy_files": [...], "effective_shared_dirs": [...], "candidates": {"shared_dirs": [...], "copy_files": [...]}, "missing_shared_dirs": [...], "missing_copy_files": [...], "editable_venv_warnings": [{"venv_dir": "...", "source": "...", "target": "..."}]}`
- When `[worktree]` is not configured (`explicit: false`), `effective_shared_dirs`
  includes `"web/node_modules"` if that directory exists in the workspace.

### `PUT /api/workspace/worktree-presets`

Validates and atomically writes `[worktree]` (`shared_dirs`, `copy_files`) into
the workspace's active `.baton/baton.toml` while preserving comments and all
other TOML tables, then hot-reloads server config.

- Request body: `{"shared_dirs": [...], "copy_files": [...], "expected_workspace"?: {"path": "...", "generation": N}}`
- Rejects unsafe/overlapping paths with `400`, or stale `expected_workspace`
  with `409` (`WORKSPACE_CHANGED`).
- Response `200`: same payload shape as `GET /api/workspace/worktree-presets`
  (with `explicit: true`).

### `preset_file_modified_reverted`

Written by the engine when a seeded `copy_files` copy inside a task or
milestone-fix worktree was modified, deleted, staged, or turned into a link
during execution and was automatically reverted to its seeded bytes.

| Field | Value |
| --- | --- |
| Actor | `engine` |
| Context | Task or milestone fix (`task_id` / `milestone_id`) |
| Message | `Restored modified preset file(s): [...]` |
| Payload | `{"files": [...]}` |

`preset_file_modified_reverted` is not a human intervention and never opens a
human decision.

## Provider Quota Visibility & Sleep-Until-Reset

### `provider_quotas` Schema & API Projection

`StateStore.get_all_quotas()` (exposed under `"quotas"` in `/api/health`,
`/api/runs/{id}`, and `/api/runs/stream` SSE snapshots) returns each tracked
provider record with:

| Field | Type & meaning |
| --- | --- |
| `provider` | Provider ID string. |
| `cooldown_until` | Unix epoch seconds (`0.0` when ready or `billing_exhausted`). |
| `remaining_sec` | Computed non-negative seconds remaining (`max(0.0, cooldown_until - now)`). |
| `reset_at` | Deterministic vendor-reported reset Unix seconds (`0.0` when unavailable or unreliable). |
| `quota_kind` | `"window_cooldown"`, `"billing_exhausted"`, or `""`. |
| `rate_limit_summary` | Sanitized short excerpt or limit type (`five_hour`, etc.). |

### `quota_waiting_until_reset`

Written by the engine (under the provider actor) when all targets for a role
are in `window_cooldown` and a deterministic `reset_at` falls within
`policies.max_quota_sleep_sec` (default `21600` seconds / 6 hours).

| Field | Value |
| --- | --- |
| Actor | Provider ID (not `"human"` / `"operator"`) |
| Context | Optional `task_id` / `milestone_id` (`TaskStatus.COOLDOWN`) |
| Message | `Sleeping {wait_sec:.1f}s until {provider} quota resets` |
| Payload | `{"provider": "...", "model": "...", "wait_sec": float, "reset_at": float}` |

`quota_waiting_until_reset` is not a human intervention (`count_human_interventions`
ignores it) and wakes immediately on run pause, stop, or a manual `node_model_updated`
reassignment to a non-cooling, non-exhausted provider.

## Remote Access Authentication & Authorization Boundaries

When `remote_auth.enabled` is true in per-device `remote_auth.json` (stored
beside `credentials.json`), only a direct loopback request that also carries a
desktop session counts as the desktop. `_is_loopback_direct()` checks the
transport: the TCP peer is loopback, `Host` is a loopback hostname, and none of
`X-Forwarded-For`, `X-Forwarded-Host`, `Forwarded` or `X-Real-IP` is present.
`_is_trusted_local_request()` is true when `_is_loopback_direct()` is true and
either remote access is disabled or the request carries a valid session whose
`kind` is `desktop`. With remote access enabled, a loopback request without a
desktop session is not the desktop: protected routes return `401 AUTH_REQUIRED`
and desktop-only routes return `403 LOCAL_DESKTOP_ONLY`. A desktop session
presented on a forwarded or non-loopback request is only an authenticated
remote session. Every non-loopback or forwarded request is subject to transport
encryption rules and session authentication (`vb_remote_session` `HttpOnly;
SameSite=Strict` cookie storing a SHA-256 hash on disk). The transport check
passes every direct loopback request, so the login page and desktop login work
before a session exists. Direct plaintext LAN HTTP returns `403
PLAINTEXT_LAN_DISABLED` until explicitly enabled in Desktop Settings; HTTPS
tunnels (`X-Forwarded-Proto: https` from a loopback peer) and Tailscale
addresses (`100.64.0.0/10` / `.ts.net`) are allowed by default. Browsers send
every cookie of the host whatever its port, so the server reads only the
`vb_remote_session` pair from the `Cookie` headers (every such header in
order, the last pair winning; exact name, surrounding whitespace and double
quotes ignored); the names and format of other cookies do not affect it.
Endpoints that take a JSON body require `Content-Type: application/json`
(`415`), at most 8 MiB (`413`) and a `Content-Length`: a body sent with
`Transfer-Encoding` and no `Content-Length` is refused with
`411 {"error": string, "code": "LENGTH_REQUIRED"}` before anything runs.

| Method and route | Audience | Contract |
| --- | --- | --- |
| `GET /api/remote-auth/session` | Public | Returns `{auth_required, authenticated, transport_allowed, is_remote, allow_remote_finalize, session?}`. |
| `POST /api/remote-auth/login` | Public (transport allowed) | Body `{code, device_label?}`. Exchanges a 12-character one-time pairing code for a `Set-Cookie` session; rate-limits after 3 bad attempts per IP with `429 AUTH_RATE_LIMITED` + `Retry-After`. |
| `POST /api/remote-auth/desktop-login` | Public (direct loopback only) | Body `{code, device_label?}`. Exchanges a one-time desktop code for a `Set-Cookie` desktop session; see [Desktop login](#desktop-login). |
| `POST /api/remote-auth/logout` | Public | Revokes the caller's `remote` session and clears the `vb_remote_session` cookie. A desktop session cannot log itself out: `409 CANNOT_REVOKE_CURRENT_SESSION`, nothing changes and no cookie is set. |
| `GET /api/remote-auth/config` | Desktop loopback only | Returns flags, bound host/port, discovered Tailscale/LAN URLs, and active devices (`session_id`, `kind`, `label`, timestamps, `current`). Remote callers receive `403 LOCAL_DESKTOP_ONLY`. |
| `PUT /api/remote-auth/config` | Desktop loopback only | Updates `{enabled?, allow_plaintext_lan?, allow_remote_finalize?}`. Each transition from disabled to enabled issues a fresh desktop session and returns `Set-Cookie`. |
| `POST /api/remote-auth/pair` | Desktop loopback only | Optional `{base_url}`. Generates a fresh 5-minute pairing code, URL (`?pair=...`), and pure-stdlib SVG QR string (`qr_svg`). Requires `enabled=true`. |
| `POST /api/remote-auth/revoke` | Desktop loopback only | Optional `{session_id}`. Revokes the specified session or all `remote` sessions and discards any pending pairing code. Targeting the caller's desktop session returns `409 CANNOT_REVOKE_CURRENT_SESSION` without changes. |

`PUT /api/remote-auth/config` returns the same snapshot as
`GET /api/remote-auth/config`. When a trusted local request changes `enabled`
from `false` to `true`, the response sets a new 30-day desktop cookie and marks
only the new session `current: true`. If the caller presents a valid desktop
session cookie, the new session replaces that session, which stops working;
a phone, unknown or expired cookie removes nothing.
Repeating `enabled: true` while already enabled keeps the current session and
returns no `Set-Cookie`. The flag changes, the new desktop session and the
removal of the replaced one are written to `remote_auth.json` in one atomic
replacement. If that write fails, the response is `500` without `Set-Cookie`
and neither the file nor the server's state changes (the presented session
stays valid), so the same request can be retried.

### Read and write failures

The server reads `remote_auth.json` before it opens its port. A missing file
means remote access is off with no sessions. If the file exists but cannot be
read (the server retries for well under a second, for example while a virus
scanner holds it) or does not contain a JSON object, the server refuses to
start with a message that names the file: starting with remote access off would
treat every local request as this computer, and the next save would erase all
paired devices. Waiting and starting again usually helps; deleting the file
turns remote access off and unpairs all devices. Invalid entries inside a valid
object are skipped, including an entry whose `token_sha256` is not 64 lowercase
hex digits or whose `created_at`, `last_seen_at` or `expires_at` is not a finite
number. A later re-read for an unknown token never fails a request
and an unreadable or invalid file changes nothing; an unreadable one is tried
again on the next unknown token.

Requests whose purpose is a change (`PUT /api/remote-auth/config`,
`POST /api/remote-auth/login`, `POST /api/remote-auth/desktop-login`,
`POST /api/remote-auth/logout`, `POST /api/remote-auth/revoke`) write
`remote_auth.json` in one atomic replacement and build their response without
writing again. A replacement refused because another program holds the file
open is retried for a fraction of a second; a temporary file is removed only
if it never replaced the target. If that write fails they return `500` without `Set-Cookie` and
change nothing, so the same request gives the intended answer once the disk is
writable again; the one exception is a spent desktop code (see
[Desktop login codes](#desktop-login-codes)). Pairing codes and failure
counters live only in memory. Bookkeeping that rides on other requests,
refreshing `last_seen_at` at most once a minute and dropping expired sessions,
is best effort: when it cannot be written the server keeps its previous state
and answers exactly as it would have after a successful write, and an expired
session is rejected either way. Routes that need no session
(`GET /api/health`, `GET /api/remote-auth/session`, `POST /api/remote-auth/login`,
`POST /api/remote-auth/desktop-login`, `POST /api/remote-auth/logout`) are
recognized before any session is looked up.

### Desktop sessions

A session has `session_id`, `kind`, `label`, `created_at`, `last_seen_at` and
`expires_at`. `kind` is `"desktop"` or `"remote"`; a session stored before
this field existed loads as `"remote"` and is written with its `kind` on the
next save. Pairing login (`POST /api/remote-auth/login`) issues a `remote`
session. Desktop sessions live in the same `remote_auth.json`, use the same
`vb_remote_session` cookie, and expire after 30 days like remote sessions. A
desktop `session_id` starts with `dsk-`; its default label is `This computer`,
and a non-blank `device_label` replaces the default (trimmed, at most 120
characters). Only the SHA-256 digest of the token is stored, never the token
itself. A desktop session counts as the desktop only on a direct loopback
request; the same cookie on any other request is a remote session. Disabling
remote access keeps stored sessions, so an unexpired desktop session works
again when remote access is re-enabled. When a request carries a token the
server does not know and `remote_auth.json` has changed since the server last
read or wrote it, the server re-reads the file and adds the sessions it does
not know, without changing its own sessions, flags, failure counters or pending
pairing code. Known limitation: several Studio instances sharing a credentials
directory each write their whole state to `remote_auth.json`, so the last
writer wins and a session issued or revoked in one instance can be lost or
brought back by another instance's later save.

### Desktop login

`POST /api/remote-auth/desktop-login` exchanges a desktop code for a desktop
session. It requires no existing session, but only a direct loopback request may
call it. It also works while remote access is disabled: the session is stored
and becomes usable when remote access is enabled. When the request presents a
valid desktop session cookie, the new session replaces it in the same write,
so opening Studio again from the same browser (each `baton ui` or `baton open`)
does not add another device; a phone, unknown or expired cookie removes
nothing, and a failed write leaves the presented session valid. Without a
non-blank `device_label` the label is `This computer`.

| Status | Body | Condition |
| --- | --- | --- |
| `200` | `{"authenticated": true, "session": {"session_id": "dsk-...", "kind": "desktop", "label": "This computer", "created_at", "expires_at"}}` and `Set-Cookie: vb_remote_session=...` | The code was valid and unused; the file is consumed. |
| `400` | `{"error": string}` | The body is not an object, `code` is missing, not a string, or blank, or `device_label` is not a string. |
| `401 INVALID_DESKTOP_CODE` | `{"error": string, "code": "INVALID_DESKTOP_CODE"}` | The code is wrong, expired, or already used, or the code file is absent or malformed. |
| `403 LOCAL_DESKTOP_ONLY` | `{"error": string, "code": "LOCAL_DESKTOP_ONLY"}` | The request is not a direct loopback request. |
| `411 LENGTH_REQUIRED` | `{"error": string, "code": "LENGTH_REQUIRED"}` | The body was sent with `Transfer-Encoding` and no `Content-Length`. |
| `413` | `{"error": string}` | The body is larger than 8 MiB. |
| `415` | `{"error": string}` | `Content-Type` is missing or not `application/json`. |
| `429 AUTH_RATE_LIMITED` | `{"error": string, "code": "AUTH_RATE_LIMITED", "retry_after_sec": integer}` and `Retry-After` | The code is not accepted and too many failed codes came from this client IP. |
| `500` | `{"error": "Internal server error"}` | The code file lock could not be taken (another process held `.desktop_login.json.lock` until the wait ran out) or the code file could not be read or deleted: nothing is issued or counted and the code stays valid for a retry. Or saving the session failed after the code was deleted: the code is spent; request a new code. No `Set-Cookie` either way. |

Invalid desktop codes share the per-IP failure counter used by pairing login.
Exponential backoff starts at the third failure. A valid desktop code bypasses
backoff and resets the counter, so callers sharing the desktop's address cannot
lock it out by sending wrong codes. A wrong, missing or expired code during
backoff receives `429`. Pairing login checks the backoff first. The session
cookie has `HttpOnly; SameSite=Strict` and adds `Secure` for HTTPS requests.

### Desktop login codes

`web_auth.issue_desktop_code(credentials_path)` creates a new one-time code and
returns the secret once; it is not persisted in plaintext. `desktop_login.json`
beside `credentials.json` contains only
`{"code_sha256": <SHA-256 hex digest>, "expires_at": <Unix seconds>}` and is
created with mode `0o600` on POSIX and inherits the credentials directory ACL
on Windows, replacing any earlier code. The launcher and server use an empty
`.desktop_login.json.lock` file in the same directory to serialize replacement
and redemption across processes; while a redemption waits for that lock, other
requests are not held up. A code expires 120 seconds after issue.
The server deletes the matching code file before issuing the session, so a
code can never be redeemed twice: if the file cannot be deleted, no session is
issued and the code stays valid. If saving the session fails after the delete,
the code is spent and the new session stays out of the active list and later
saves. The server deletes expired or malformed files when it can (they are
rejected either way) and leaves an unexpired file in place after a wrong code.

### Revocation and configuration snapshot

`GET /api/remote-auth/config` lists active sessions in `sessions`; each item has
`session_id`, `kind`, `label`, `created_at`, `last_seen_at`, `expires_at` and
`current`. `current` is `true` only for the session that made the request and
`false` for every other item, including all items when no valid cookie is
present. Building the snapshot and marking `current` are read-only operations.
Configuration changes and revocations remove already expired entries in the
same write as the change. If a session expires during that write, the response
omits it and leaves cleanup to a later write.

`POST /api/remote-auth/revoke` returns `200` with `revoked` (the number of
active sessions revoked) followed by the same keys as `GET /api/remote-auth/config`.
Cleanup of expired entries does not increase `revoked`.
Every `200` response invalidates any unused pairing code, including when an
unknown ID yields `revoked: 0`. An omitted or empty `session_id` removes all
`remote` sessions and keeps desktop sessions. A specific ID targets one session
of either kind. With remote access disabled, a direct loopback caller can
revoke its own `remote` session. Targeting the caller's desktop session returns
`409 {"error": string, "code": "CANNOT_REVOKE_CURRENT_SESSION"}` and changes
nothing. A failed revocation write returns `500` and preserves the sessions
and any pending pairing code. The caller can retry the same request.

### Opening Studio on the desktop

HTTP access logs (error responses, and every request with
`VIBEBATON_ACCESS_LOG=1`) replace the values of the `desktop` and `pair` query
parameters with `REDACTED`; the path, other parameters and the status code are
kept. Parameter names are matched after percent-decoding and ignoring case,
with `&` or `;` as separators, and the same applies to error messages that
quote a malformed request line. This keeps desktop and pairing codes out of
those logs.

When remote access is enabled, `baton ui` creates a desktop code before opening
the automatic window and opens `<url>/?desktop=<code>`; when remote access is
disabled it opens the plain URL. With `--no-open` it creates no code and prints
a hint to run `baton open` on this computer. `baton open` takes `--port`
(default `7860`) and `--app`, creates a desktop code, and opens
`http://127.0.0.1:<port>/?desktop=<code>` the same way `baton ui` opens its
window, printing the same notice as `baton ui` when `--app` finds no Edge or
Chrome. It first connects to `127.0.0.1:<port>` for at most one second; if
nothing listens it prints how to start Studio, creates no code and exits with
status `1`. If the code cannot be written it prints the reason and exits with
status `2`. The code itself is never printed. Studio removes `desktop` from the
address bar, exchanges the code at
`POST /api/remote-auth/desktop-login`, and continues; a code that cannot be
exchanged leaves the login page to explain the next step. The code file is
written beside the credentials, so only the same local user can create one.

Host OS & admin mutations (`POST /api/credentials`, `POST /api/cli-registry/install`,
`POST /api/cli-registry/login`, `/api/workspace/browse`, `/api/workspace/select`,
`/api/workspace/open`, `/api/workspace/init-git`, `/api/remote-auth/*`,
`PUT /api/assistant/config`, `POST /api/assistant/probe`) always
reject remote callers with `403 LOCAL_DESKTOP_ONLY`. The assistant configuration stores
the API key and names the endpoint the server calls, so only the desktop may write or
probe it; `GET /api/assistant/config` stays readable. An assistant card is checked per
action when it is confirmed: `POST /api/assistant/cards/{id}/confirm` answers
`403 LOCAL_DESKTOP_ONLY` to a remote caller for `switch_workspace` and `init_git`, the
two actions whose HTTP routes are desktop-only, before any replay and without changing
the card, which the desktop can still confirm. The `refresh` and `dismiss` routes refuse
such a card the same way. Other cards run for a paired session. A request counts as
remote when it carries `X-Forwarded-For`, `X-Forwarded-Host`, `Forwarded` or `X-Real-IP`,
whatever its peer address. While remote access is enabled, a proxy on the same
machine that adds none of these and presents a loopback `Host` cannot obtain a
desktop session on its own; it is treated as a remote request and needs a
session like any other remote client.

Remote access is the only session authentication layer. When it is disabled,
exposing the port through a tunnel or proxy gives no protection: Studio does
not authenticate clients, and its Host and origin checks are not access
control.

While `allow_remote_finalize`
remains `false` (the default), remote callers receive `403
REMOTE_FINALIZE_DISABLED` for `POST /api/runs/{id}/finalize` (`action: "approve"`)
and `POST /api/runs/{id}/rollback`, whereas read routes, `/api/runs/stream`,
`control`, `resolve`, `retry`, and `revise` remain permitted once paired.



