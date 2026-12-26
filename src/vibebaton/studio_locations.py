"""Studio's location catalogue and hash address grammar."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Literal, NotRequired, TypedDict
from urllib.parse import parse_qsl, quote, quote_plus, unquote


LocationKind = Literal["page", "panel", "group", "tab", "dialog", "overlay"]
Availability = Literal["local", "not_lab"]
AssistantAccess = Literal["allowed", "link_only", "never"]


class LocationParam(TypedDict):
    type: Literal["enum", "run_task", "run_milestone", "term", "int"]
    values: NotRequired[tuple[str, ...]]
    min: NotRequired[int]
    max: NotRequired[int]


class LocationRoute(TypedDict):
    path: str | None
    query: dict[str, str]
    attach_to: NotRequired[tuple[str, ...]]


class StudioLocation(TypedDict):
    id: str
    parent: str | None
    kind: LocationKind
    label_zh: str
    label_en: str
    route: LocationRoute | None
    params: dict[str, LocationParam]
    requires: tuple[Availability, ...]
    assistant: AssistantAccess


def _entry(
    location_id: str,
    parent: str | None,
    kind: LocationKind,
    label_zh: str,
    label_en: str,
    *,
    path: str | None = None,
    query: dict[str, str] | None = None,
    params: dict[str, LocationParam] | None = None,
    requires: tuple[Availability, ...] = (),
    assistant: AssistantAccess = "allowed",
    attach_to: tuple[str, ...] = (),
) -> StudioLocation:
    route: LocationRoute | None = None
    if assistant != "never":
        route = {"path": path, "query": query or {}}
        if attach_to:
            route["attach_to"] = attach_to
    return {
        "id": location_id, "parent": parent, "kind": kind,
        "label_zh": label_zh, "label_en": label_en,
        "route": route, "params": params or {}, "requires": requires, "assistant": assistant,
    }


_BLUEPRINT = "/blueprint"
_LAB = "/lab"
_RECIPE = "recipe="
_PREFERENCES = "/settings/preferences"
_NOTIFICATIONS = "/settings/notifications"
_PROVIDERS = "/settings/providers"
_ASSISTANT = "/settings/assistant"
_WORKFLOW = "/settings/workflow"
_DATA = "/settings/data"
_REMOTE = "/settings/remote"
_APPEARANCE = "/settings/appearance"
_PERSONALIZATION = "/settings/personalization"
_BUILD = "/run/{runId}/build"
_SIGNOFF = "/run/{runId}/signoff"
_GLOBAL_PAGES = ("page.blueprint", "page.lab", "run.build", "run.signoff")

# Addresses that moved to another page. Links saved before the move still open the right place.
MOVED_ADDRESSES: dict[str, str] = {
    f"{_PREFERENCES}?group=appearance": f"{_APPEARANCE}?group=appearance",
    f"{_PREFERENCES}?group=reading": f"{_PERSONALIZATION}?group=reading",
    f"{_PREFERENCES}?group=expression": f"{_PERSONALIZATION}?group=expression",
    f"{_PREFERENCES}?group=advanced": f"{_DATA}?group=advanced",
    f"{_PROVIDERS}?group=scan": f"{_DATA}?group=advanced",
    "/settings/project": _WORKFLOW,
    **{f"/settings/project?group={group}": f"{_WORKFLOW}?group={group}"
       for group in ("run-policy", "diagnosis", "worktree-presets", "roles")},
    "/settings/roles": _WORKFLOW,
    "/settings/roles?group=roles": f"{_WORKFLOW}?group=roles",
    "/settings/roles?group=lineups": f"{_WORKFLOW}?group=lineups",
    "/settings/roles?dialog=pricing": f"{_WORKFLOW}?dialog=pricing",
    f"{_DATA}?group=lineups": f"{_WORKFLOW}?group=lineups",
    f"{_DATA}?dialog=pricing": f"{_WORKFLOW}?dialog=pricing",
    f"{_DATA}?group=session": _BLUEPRINT,
    f"{_NOTIFICATIONS}?group=engine-alerts": f"{_NOTIFICATIONS}?group=permission",
    f"{_NOTIFICATIONS}?group=channels": f"{_NOTIFICATIONS}?group=permission",
}


# Order follows the RFC table and is the order in which parsed sub-locations land.
LOCATIONS: tuple[StudioLocation, ...] = (
    _entry("page.blueprint", None, "page", "蓝图", "Blueprint", path=_BLUEPRINT),
    _entry("page.lab", None, "page", "实验室", "Lab", path=_LAB),
    _entry("page.lab.recipe", "page.lab", "page", "实验室", "Lab", path=_RECIPE, assistant="link_only"),
    _entry("settings.preferences", None, "page", "常规", "General", path=_PREFERENCES),
    _entry("settings.appearance", None, "page", "外观", "Appearance", path=_APPEARANCE),
    _entry("settings.providers", None, "page", "配置", "Providers", path=_PROVIDERS),
    _entry("settings.assistant", None, "page", "助手", "Assistant", path=_ASSISTANT),
    _entry("settings.personalization", None, "page", "个性化", "Personalization", path=_PERSONALIZATION),
    _entry("settings.workflow", None, "page", "工作流", "Workflow", path=_WORKFLOW),
    _entry("settings.notifications", None, "page", "通知", "Notifications", path=_NOTIFICATIONS),
    _entry("settings.remote", None, "page", "远程控制", "Remote control", path=_REMOTE),
    _entry("settings.data", None, "page", "系统", "System", path=_DATA),
    _entry("run.build", None, "page", "施工", "Build", path=_BUILD),
    _entry("run.signoff", None, "page", "验收", "Sign-off", path=_SIGNOFF),

    # Ids outlive the page a group sits on, so the moved groups keep theirs.
    _entry("settings.preferences.storage", "settings.preferences", "group", "项目与数据", "Project and data",
           path=_PREFERENCES, query={"group": "storage"}, requires=("local",)),
    _entry("settings.preferences.sound", "settings.preferences", "group", "语言与声音", "Language and sound",
           path=_PREFERENCES, query={"group": "sound"}),
    _entry("settings.preferences.appearance", "settings.appearance", "group", "主题与字体", "Theme and fonts",
           path=_APPEARANCE, query={"group": "appearance"}),
    _entry("settings.appearance.motion", "settings.appearance", "group", "动效", "Motion",
           path=_APPEARANCE, query={"group": "motion"}),
    _entry("settings.providers.tools", "settings.providers", "group", "已配置的供应商", "Configured providers",
           path=_PROVIDERS, query={"group": "tools"}, requires=("local",)),
    _entry("settings.providers.credentials", "settings.providers", "group", "待配置的供应商", "Providers to set up",
           path=_PROVIDERS, query={"group": "credentials"}, requires=("local",)),
    _entry("settings.assistant.model", "settings.assistant", "group", "助手模型", "Assistant model",
           path=_ASSISTANT, query={"group": "model"}, requires=("local",)),
    _entry("settings.assistant.persona", "settings.assistant", "group", "助手人设", "Assistant persona",
           path=_ASSISTANT, query={"group": "persona"}, requires=("local",)),
    _entry("settings.personalization.instructions", "settings.personalization", "group", "自定义指令", "Custom instructions",
           path=_PERSONALIZATION, query={"group": "instructions"}, requires=("local",)),
    _entry("settings.preferences.expression", "settings.personalization", "group", "验收风格", "Sign-off style",
           path=_PERSONALIZATION, query={"group": "expression"}),
    _entry("settings.preferences.reading", "settings.personalization", "group", "术语透镜", "Term Lens",
           path=_PERSONALIZATION, query={"group": "reading"}),
    _entry("settings.personalization.memory", "settings.personalization", "group", "记忆", "Memory",
           path=_PERSONALIZATION, query={"group": "memory"}, requires=("local",)),
    _entry("settings.project.roles", "settings.workflow", "group", "模型分工", "Roles and models",
           path=_WORKFLOW, query={"group": "roles"}, requires=("local",)),
    _entry("settings.workflow.automatic", "settings.workflow", "group", "自动分配", "Automatic assignment",
           path=_WORKFLOW, query={"group": "automatic"}, requires=("local",)),
    _entry("settings.data.lineups", "settings.workflow", "group", "已保存的阵容", "Saved lineups",
           path=_WORKFLOW, query={"group": "lineups"}, requires=("local",)),
    _entry("settings.project.run-policy", "settings.workflow", "group", "审批", "Approvals",
           path=_WORKFLOW, query={"group": "run-policy"}, requires=("local",)),
    _entry("settings.workflow.limits", "settings.workflow", "group", "用量上限", "Usage limits",
           path=_WORKFLOW, query={"group": "limits"}, requires=("local",)),
    _entry("settings.data.pricing", "settings.workflow", "dialog", "模型单价", "Model pricing",
           path=_WORKFLOW, query={"dialog": "pricing"}, requires=("local",)),
    _entry("settings.project.diagnosis", "settings.workflow", "group", "失败诊断", "Failure diagnosis",
           path=_WORKFLOW, query={"group": "diagnosis"}, requires=("local",)),
    _entry("settings.project.worktree-presets", "settings.workflow", "group", "任务工作树预置", "Task worktree presets",
           path=_WORKFLOW, query={"group": "worktree-presets"}, requires=("local",)),
    _entry("settings.notifications.alert-events", "settings.notifications", "group", "通知事项", "What to notify about",
           path=_NOTIFICATIONS, query={"group": "alert-events"}),
    _entry("settings.notifications.permission", "settings.notifications", "group", "通知方式", "How to notify",
           path=_NOTIFICATIONS, query={"group": "permission"}),
    _entry("settings.notifications.quiet-hours", "settings.notifications", "group", "免打扰", "Do not disturb",
           path=_NOTIFICATIONS, query={"group": "quiet-hours"}),
    _entry("settings.data.desktop", "settings.data", "group", "启动与重启", "Launch and restart",
           path=_DATA, query={"group": "desktop"}, requires=("local",)),
    _entry("settings.data.cases", "settings.data", "group", "案例", "Cases",
           path=_DATA, query={"group": "cases"}),
    _entry("settings.preferences.advanced", "settings.data", "group", "实验功能", "Experiments",
           path=_DATA, query={"group": "advanced"}, requires=("local",)),
    _entry("settings.data.about", "settings.data", "group", "关于", "About",
           path=_DATA, query={"group": "about"}),

    _entry("run.build.overview", "run.build", "panel", "运行总览", "Run overview",
           path=_BUILD, query={"panel": "overview"}),
    _entry("run.build.setup", "run.build", "panel", "就绪向导", "Setup wizard",
           path=_BUILD, query={"panel": "setup"}),
    _entry("run.build.decision", "run.build", "panel", "待决事项", "Pending decision",
           path=_BUILD, query={"panel": "decision"}),
    _entry("run.build.failure", "run.build", "panel", "失败处置", "Failure handling",
           path=_BUILD, query={"panel": "failure"}),
    _entry("run.build.task", "run.build", "panel", "施工任务", "Build task",
           path=_BUILD, params={"task": {"type": "run_task"}}),
    _entry("run.build.milestone", "run.build", "panel", "里程碑", "Milestone",
           path=_BUILD, params={"milestone": {"type": "run_milestone"}}),
    _entry("run.build.export-case", "run.build", "dialog", "导出案例", "Export case",
           path=_BUILD, query={"dialog": "export-case"}, requires=("local",)),

    _entry("run.build.dock.timeline", "run.build", "tab", "时间线", "Timeline",
           path=_BUILD, query={"dock": "timeline"}),
    _entry("run.build.dock.terminal", "run.build", "tab", "模型调用", "Model calls",
           path=_BUILD, query={"dock": "terminal"}),
    _entry("run.build.dock.gates", "run.build", "tab", "门禁", "Gates",
           path=_BUILD, query={"dock": "gates"}),
    _entry("run.build.dock.relay", "run.build", "tab", "接力", "Relay",
           path=_BUILD, query={"dock": "relay"}),
    _entry("run.signoff.dock.timeline", "run.signoff", "tab", "时间线", "Timeline",
           path=_SIGNOFF, query={"dock": "timeline"}),
    _entry("run.signoff.dock.terminal", "run.signoff", "tab", "模型调用", "Model calls",
           path=_SIGNOFF, query={"dock": "terminal"}),
    _entry("run.signoff.dock.gates", "run.signoff", "tab", "门禁", "Gates",
           path=_SIGNOFF, query={"dock": "gates"}),
    _entry("run.signoff.dock.relay", "run.signoff", "tab", "接力", "Relay",
           path=_SIGNOFF, query={"dock": "relay"}),

    _entry("run.signoff.lineage", "run.signoff", "group", "时间机器", "Time machine",
           path=_SIGNOFF, query={"section": "lineage"}),
    _entry("run.signoff.kpis", "run.signoff", "group", "指标", "Metrics",
           path=_SIGNOFF, query={"section": "kpis"}),
    _entry("run.signoff.approvals", "run.signoff", "group", "放行记录", "Approval history",
           path=_SIGNOFF, query={"section": "approvals"}),
    _entry("run.signoff.evidence", "run.signoff", "group", "证据矩阵", "Evidence matrix",
           path=_SIGNOFF, query={"section": "evidence"}),
    _entry("run.signoff.files", "run.signoff", "group", "变更文件", "Changed files",
           path=_SIGNOFF, query={"section": "files"}),
    _entry("run.signoff.criterion", "run.signoff.evidence", "group", "验收条目", "Acceptance criterion",
           path=_SIGNOFF, query={"section": "evidence"}, params={"criterion": {"type": "int", "min": 1, "max": 999}}),
    _entry("run.signoff.task", "run.signoff", "panel", "验收任务详情", "Sign-off task details",
           path=_SIGNOFF, params={"task": {"type": "run_task"}}),

    _entry("blueprint.setup", "page.blueprint", "panel", "就绪向导", "Setup wizard",
           path=_BLUEPRINT, query={"panel": "setup"}),
    _entry("overlay.glossary", None, "overlay", "术语表", "Glossary",
           query={"overlay": "glossary"}, attach_to=_GLOBAL_PAGES),
    _entry("overlay.glossary.term", "overlay.glossary", "overlay", "术语词条", "Glossary term",
           query={"overlay": "glossary"}, params={"term": {"type": "term"}}, attach_to=_GLOBAL_PAGES),
    _entry("overlay.briefing", None, "dialog", "晨报", "Morning briefing",
           query={"overlay": "briefing"}, attach_to=_GLOBAL_PAGES, requires=("local",)),
    _entry("overlay.memory", None, "overlay", "助手记忆", "Assistant memory",
           query={"overlay": "memory"}, attach_to=_GLOBAL_PAGES),
    _entry("overlay.inbox", None, "overlay", "待决收件箱", "Decision inbox",
           query={"overlay": "inbox"}, attach_to=_GLOBAL_PAGES, requires=("local", "not_lab")),
    _entry("lab.guide", "page.lab", "dialog", "实验室指南", "Lab guide",
           path=_LAB, query={"dialog": "guide"}),
    _entry("lab.import", "page.lab", "dialog", "导入配方或案例", "Import recipe or case",
           path=_LAB, query={"dialog": "import"}),
    _entry("lab.export", "page.lab", "dialog", "导出配方", "Export recipe",
           path=_LAB, query={"dialog": "export"}),
    _entry("lab.tour", "page.lab", "overlay", "实验室导览", "Lab tour",
           query={"overlay": "tour"}, attach_to=("page.lab",)),

    _entry("run.build.stop-confirm", "run.build", "dialog", "停止施工确认", "Confirm stopping the build", assistant="never"),
    _entry("run.signoff.stop-confirm", "run.signoff", "dialog", "停止运行确认", "Confirm stopping the run", assistant="never"),
    _entry("blueprint.reset-confirm", "page.blueprint", "dialog", "重置蓝图确认", "Confirm blueprint reset", assistant="never"),
    _entry("blueprint.install-cli", "page.blueprint", "dialog", "安装命令行工具", "Install CLI", assistant="never"),
    _entry("run.signoff.rollback-preview", "run.signoff", "dialog", "回退预览", "Rollback preview", assistant="never"),
    _entry("blueprint.launch-confirm", "page.blueprint", "dialog", "开始施工确认", "Confirm launch", assistant="never"),
    _entry("blueprint.cross-review-confirm", "page.blueprint", "dialog", "交叉审阅确认", "Confirm cross-review", assistant="never"),
    _entry("blueprint.launch-confirm.review-separation", "page.blueprint", "group",
           "评审分离策略", "Review separation policy", assistant="never"),
    _entry("run.build.review-separation", "run.build", "group",
           "节点模型冲突", "Node model conflicts", assistant="never"),
    _entry("lab.review-separation", "page.lab", "group",
           "评审分离状态", "Review separation status", assistant="never"),
    _entry("run.signoff.review-separation", "run.signoff", "group",
           "单次评审分离豁免", "One-time review separation waivers", assistant="never"),
    _entry("run.signoff.revise", "run.signoff", "dialog", "返修确认", "Confirm revision", assistant="never"),
    _entry("run.build.failure.retry-confirm", "run.build", "dialog", "重试失败任务确认", "Confirm retrying failed task", assistant="never"),
    _entry("settings.project.diagnosis-confirm", "settings.workflow", "dialog", "诊断设置确认", "Confirm diagnosis settings", assistant="never"),
    _entry("blueprint.rfc.restore-confirm", "page.blueprint", "dialog", "恢复 RFC 确认", "Confirm RFC restore", assistant="never"),
)


# ALL_GLOSSARY_TERM_IDS from web/src/data/glossary/manifest.ts, in display order.
LOCATION_TERM_IDS: tuple[str, ...] = (
    "rfc", "plan-dag", "milestone", "gate", "critical-task", "routine-task", "battle-report",
    "waiting-human", "golden-example", "allowed-paths", "baton-backup", "guided-mode", "pro-mode",
    "studio", "canvas", "preset", "recipe", "lineup", "role", "provider", "cli-driver",
    "budget-profile", "specialist-panel", "synthesizer", "consultation-trace", "mechanical-gate", "ai-review",
    "final-gate", "sign-off", "rollback", "circuit-breaker", "quota-cooldown", "fallback-chain",
    "daemon", "overnight-run", "dev-branch", "blueprint-card", "brainstorm", "case-bundle",

    "repository", "commit", "branch", "merge", "rebase", "worktree", "tag", "stash", "diff",
    "conflict", "clone", "remote", "push", "pull", "fetch", "origin", "main-branch", "head",
    "detached-head", "staging-area", "working-tree", "gitignore", "commit-message", "commit-hash",
    "log", "checkout", "switch", "reset", "revert", "cherry-pick", "squash", "fast-forward",
    "upstream", "pull-request", "fork", "blame", "submodule", "hook",

    "llm", "token", "context-window", "prompt", "system-prompt", "temperature", "hallucination",
    "agent", "tool-call", "mcp", "model", "reasoning-effort", "inference", "fine-tuning",
    "embedding", "rag", "multi-agent", "orchestration", "coding-agent", "subscription-plan",
    "api-key", "prompt-caching", "input-tokens", "output-tokens", "streaming", "structured-output",
    "json-mode", "few-shot", "chain-of-thought", "guardrails", "model-routing", "evals",
    "benchmark", "knowledge-cutoff", "multimodal", "vibe-coding", "human-in-the-loop",
    "headless-mode",

    "unit-test", "integration-test", "ci", "lint", "type-check", "refactor", "tech-debt", "dag",
    "idempotent", "atomic-write", "end-to-end-test", "regression", "test-coverage", "mock",
    "fixture", "assertion", "build", "dependency", "package-manager", "lockfile", "semver",
    "monorepo", "module", "interface", "contract", "schema", "acceptance-criteria", "spec",
    "code-review", "deployment", "environment-variable", "config-file", "logging",
    "race-condition", "concurrency", "cli", "sandbox", "backup",

    "http", "rest", "json", "status-code", "sse", "websocket", "cors", "localhost", "port",
    "endpoint", "api", "url", "query-string", "request", "response", "header", "body",
    "get-request", "post-request", "put-request", "frontend", "backend", "server", "client",
    "browser", "dom", "html", "css", "javascript", "typescript", "react", "vite", "cookie",
    "local-storage", "https", "dns", "proxy", "latency",

    "404", "500", "timeout", "enoent", "eaddrinuse", "merge-conflict", "type-error",
    "import-error", "rate-limit", "auth-error", "400", "401", "403", "409", "429", "502", "503",
    "syntax-error", "null-reference", "stack-trace", "exit-code", "command-not-found",
    "permission-denied", "eacces", "econnrefused", "out-of-memory", "dependency-conflict",
    "version-mismatch", "encoding-error", "path-too-long", "file-locked", "dirty-working-tree",
    "detached-head-error", "test-failure", "flaky-test", "infinite-loop", "deadlock",
    "quota-exceeded",
)

_BY_ID = {entry["id"]: entry for entry in LOCATIONS}
_TERM_IDS = frozenset(LOCATION_TERM_IDS)
_PRIMARY_PARAMS = {"panel", "task", "milestone", "section", "group", "dialog"}
_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_PLACEHOLDERS = {"run_task": "{taskId}", "run_milestone": "{milestoneId}", "term": "{termId}", "int": "{n}"}
_RECIPE_EXAMPLE = "#recipe=eyJ2IjoxfQ"

RouteParams = dict[str, str]
ParsedRoute = tuple[str, RouteParams, list[tuple[str, RouteParams]], str | None]


class InvalidStudioRoute(ValueError):
    """An address error with the known page and target available for fallback."""

    def __init__(self, reason: str, *, location_id: str | None = None) -> None:
        super().__init__(f"Invalid Studio route: {reason}")
        self.location_id = location_id
        self.parsed: ParsedRoute | None = None


def _invalid(reason: str) -> InvalidStudioRoute:
    return InvalidStudioRoute(reason)


def location(location_id: str) -> StudioLocation:
    """Look up a registry entry by its id."""
    try:
        return _BY_ID[location_id]
    except KeyError:
        raise _invalid(f"unknown location {location_id!r}") from None


def parent_chain(location_id: str) -> tuple[str, ...]:
    """Return ancestor ids, starting at the immediate parent."""
    chain: list[str] = []
    parent = location(location_id)["parent"]
    while parent is not None:
        chain.append(parent)
        parent = location(parent)["parent"]
    return tuple(chain)


def assistant_locations() -> tuple[StudioLocation, ...]:
    """Return locations the assistant may link to, in registry order."""
    return tuple(entry for entry in LOCATIONS if entry["assistant"] == "allowed")


def page_of(location_id: str) -> str:
    """Return the enclosing page id, or an overlay's first registered host."""
    entry = location(location_id)
    if entry["kind"] == "page":
        return location_id
    route = entry["route"]
    if route is not None and (hosts := route.get("attach_to")):
        return hosts[0]
    return next(parent for parent in parent_chain(location_id) if location(parent)["kind"] == "page")


def _route_of(entry: StudioLocation) -> LocationRoute:
    route = entry["route"]
    if route is None:
        raise _invalid(f"{entry['id']!r} has no address")
    return route


def _parse_page(raw: str, path: str, registry: Sequence[StudioLocation]) -> tuple[StudioLocation, RouteParams]:
    if path == "/settings":
        path = _PREFERENCES
    for entry in registry:
        route = entry["route"]
        if entry["kind"] != "page" or route is None or route["path"] is None:
            continue
        template = route["path"]
        if template == _RECIPE:
            if raw.startswith(template) and len(raw) > len(template):
                return entry, {"recipeHash": "#" + raw}
            continue
        if "{runId}" not in template:
            if template == path:
                return entry, {}
            continue
        pattern = re.escape(template).replace(r"\{runId\}", r"([^/]+)")
        match = re.fullmatch(pattern, path)
        if match:
            encoded_id = match[1]
            if _BAD_ESCAPE.search(encoded_id):
                raise _invalid("malformed runId encoding")
            try:
                run_id = unquote(encoded_id, errors="strict")
                run_id.encode("utf-8")
            except UnicodeError:
                raise _invalid("malformed runId encoding") from None
            if not run_id.strip():
                raise _invalid("runId is empty")
            return entry, {"runId": run_id}
    raise _invalid("unknown page")


def _validate_parameter(
    name: str, spec: LocationParam, value: str, *, location_id: str | None = None,
) -> None:
    kind = spec["type"]
    if kind == "enum":
        valid = value in spec["values"]
    elif kind == "term":
        valid = value in _TERM_IDS
    elif kind == "int":
        minimum, maximum = spec["min"], spec["max"]
        digits = value.lstrip("0") or "0"
        valid = (re.fullmatch(r"[0-9]+", value) is not None and len(digits) <= len(str(maximum))
                 and minimum <= int(digits) <= maximum)
    else:
        valid = bool(value.strip())
    if not valid:
        raise InvalidStudioRoute(f"invalid value for {name!r}: {value!r}", location_id=location_id)


def _parse_subs(
    page: StudioLocation, query: RouteParams, registry: Sequence[StudioLocation],
) -> list[tuple[str, RouteParams]]:
    if len(query.keys() & _PRIMARY_PARAMS) > 1:
        raise _invalid("panel, task, milestone, section, group and dialog are mutually exclusive")

    matches: list[tuple[StudioLocation, LocationRoute]] = []
    page_path = _route_of(page)["path"]
    for entry in registry:
        route = entry["route"]
        if route is None or entry["kind"] == "page":
            continue
        applies = (page["id"] in route.get("attach_to", ()) if route["path"] is None
                   else route["path"] == page_path)
        if (applies and entry["params"].keys() <= query.keys()
                and all(query.get(name) == value for name, value in route["query"].items())):
            matches.append((entry, route))

    # Evidence rows and glossary terms take the place of their matching parent.
    matched_parents = {entry["parent"] for entry, _ in matches}
    used: set[str] = set()
    subs: list[tuple[str, RouteParams]] = []
    for entry, route in matches:
        if entry["id"] in matched_parents:
            continue
        fixed = route["query"]
        if entry["kind"] == "dialog" and "overlay" in query and "overlay" not in fixed:
            raise _invalid("a dialog cannot be combined with an overlay")
        sub_params: RouteParams = {}
        for name, spec in entry["params"].items():
            value = query[name]
            _validate_parameter(name, spec, value, location_id=entry["id"])
            sub_params[name] = value
        used.update(fixed, sub_params)
        subs.append((entry["id"], sub_params))

    if unused := query.keys() - used:
        raise _invalid(f"unregistered or invalid position parameter {min(unused)!r}")
    return subs


def _query_text(value: str) -> str:
    # URLSearchParams converts input to Unicode scalar values before decoding or encoding.
    return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def parse_route(route: str, *, registry: Sequence[StudioLocation] = LOCATIONS) -> ParsedRoute:
    """Parse a page, its path params, ordered sub-locations and run workspace.

    Sub-location params are the decoded strings for its variable query keys.
    Fixed query values are represented by the sub-location id.
    """
    if not isinstance(route, str) or not route:
        raise _invalid("expected a hash address")
    raw = route.removeprefix("#")
    raw = MOVED_ADDRESSES.get(raw, raw)
    path, _, raw_query = raw.partition("?")
    page, params = _parse_page(raw, path.rstrip("/"), registry)
    if "recipeHash" in params:
        return page["id"], params, [], None

    try:
        query: RouteParams = {}
        for name, value in parse_qsl(_query_text(raw_query), keep_blank_values=True):
            if name in query:
                raise _invalid(f"duplicate parameter {name!r}")
            query[name] = value
        workspace = query.pop("workspace", None)
        if workspace is not None and (not workspace or "runId" not in params):
            raise _invalid("workspace must be nonempty and used on a run address")
        subs = _parse_subs(page, query, registry) if query else []
    except InvalidStudioRoute as error:
        failed = [(error.location_id, {})] if error.location_id is not None else []
        error.parsed = (page["id"], params, failed, None)
        raise
    return page["id"], params, subs, workspace


def _encode_query(value: str) -> str:
    return quote_plus(_query_text(value), safe="*").replace("~", "%7E")


def _hash(path: str, encoded_query: Mapping[str, str]) -> str:
    query = "&".join(f"{name}={value}" for name, value in encoded_query.items())
    return "#" + path + ("?" + query if query else "")


def format_route(location_id: str, params: Mapping[str, str | int]) -> str:
    """Build the canonical hash for one location and its supplied params.

    A shared Lab link takes its original ``recipeHash``. An overlay takes an
    optional ``page`` id and defaults to its first registered host.
    """
    entry = location(location_id)
    route = _route_of(entry)
    values = dict(params)
    path = route["path"]
    if path is None:
        hosts = route["attach_to"]
        page = values.pop("page", hosts[0])
        if not isinstance(page, str) or page not in hosts:
            raise _invalid(f"{location_id!r} cannot attach to {page!r}")
        path = _route_of(location(page))["path"]
        assert path is not None

    if path == _RECIPE:
        raw = values.pop("recipeHash", None)
        if values or not isinstance(raw, str):
            raise _invalid("expected a recipeHash")
        payload = raw.removeprefix("#")
        if not payload.startswith(_RECIPE) or len(payload) == len(_RECIPE):
            raise _invalid("expected a #recipe= address with a payload")
        return "#" + payload

    encoded_query: dict[str, str] = {}
    if "{runId}" in path:
        run_id = values.pop("runId", None)
        if not isinstance(run_id, str) or not run_id.strip():
            raise _invalid("expected a nonempty runId")
        try:
            encoded_id = quote(run_id, safe="-_.!~*'()")
        except UnicodeEncodeError:
            raise _invalid("malformed runId encoding") from None
        path = path.replace("{runId}", encoded_id)
        if "workspace" in values:
            workspace = values.pop("workspace")
            if not isinstance(workspace, str) or not workspace:
                raise _invalid("workspace must be nonempty")
            encoded_query["workspace"] = _encode_query(workspace)

    for name, fixed in route["query"].items():
        if values.pop(name, fixed) != fixed:
            raise _invalid(f"{name!r} must be {fixed!r} for {location_id!r}")
        encoded_query[name] = _encode_query(fixed)
    for name, spec in entry["params"].items():
        value = values.pop(name, None)
        if spec["type"] == "int" and type(value) is int:
            value = str(value)
        if not isinstance(value, str):
            raise _invalid(f"expected a value for {name!r}")
        _validate_parameter(name, spec, value)
        encoded_query[name] = _encode_query(value)
    if values:
        raise _invalid(f"unregistered parameter {next(iter(values))!r} for {location_id!r}")
    return _hash(path, encoded_query)


def example_route(location_id: str) -> str:
    """Return a hash template with unencoded placeholders for runtime ids."""
    entry = location(location_id)
    route = _route_of(entry)
    path = _route_of(location(page_of(location_id)))["path"]
    assert path is not None
    if path == _RECIPE:
        return _RECIPE_EXAMPLE

    query = {name: _encode_query(value) for name, value in route["query"].items()}
    for name, spec in entry["params"].items():
        kind = spec["type"]
        query[name] = _encode_query(spec["values"][0]) if kind == "enum" else _PLACEHOLDERS[kind]
    return _hash(path, query)
