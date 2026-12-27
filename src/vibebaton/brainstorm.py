"""Guided-mode architecture brainstorm: multi-turn chat -> RFC draft -> Blueprint Card contracts.

Copy rule: every string here talks to the user as the owner of the project, in plain words.
No condescending labels (see the anti-condescension guard in the Stage 6 RFC).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import tempfile
from collections import Counter
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

from ._atomic_fs import atomic_replace, suppress_unlink
from .config import BatonConfig, FallbackTarget, ProviderConfig
from .evidence import acceptance_criteria
from .regression_lock import FULL_COMMAND, has_regression_runner
from .model_catalog import (
    BUNDLED_MODELS, TIER_RECOMMENDATIONS, ModelCatalogEntry, is_auto_adoptable, latest_in_line, normalize_spec,
    recommend_role_assignment,
)
from .rfc_checker import RFCReadiness, check_rfc_readiness, extract_verification_commands
from .schemas import CriterionBinding, SchemaValidationError, extract_json_object
from .workflow_recommend import ProjectSize, ReadinessSnapshot

RFC_RELATIVE_PATH = Path(".baton") / "00_RFC.md"
OFFLINE_ENV_VARS = ("VIBEBATON_OFFLINE_BRAINSTORM", "VIBEBATON_BRAINSTORM_OFFLINE")
REQUIRED_HEADINGS = (
    "Goals",
    "Constraints",
    "Non-Goals",
    "Architecture & Deliverables",
    "Verification & Acceptance Criteria",
)

# Runners may return the legacy (provider, text) or (provider, model, text).
# Only the latter can report a model separately from the provider.
BrainstormDispatch = Callable[[str], tuple[str, str] | tuple[str, str, str]]


class ChatMessage(TypedDict):
    role: Literal["user", "assistant"]
    content: str


class BlueprintCard(TypedDict):
    title: str
    summary: str
    deliverables: list[str]
    touched_areas: list[str]
    verification_plan: list[str]
    readiness_score: int  # 0-100, mirrors check_rfc_readiness(rfc_markdown)["score"]
    ready_to_launch: bool


ChecklistId = Literal["what", "who", "scope", "limits", "done"]
ChecklistStatus = Literal["clear", "assumed", "open"]
CHECKLIST_IDS: tuple[ChecklistId, ...] = ("what", "who", "scope", "limits", "done")


class ChecklistItem(TypedDict):
    id: ChecklistId
    status: ChecklistStatus
    value: str  # one plain sentence; "" while the item is still open


class BrainstormGuide(TypedDict):
    question: str  # the single question of this turn; "" when nothing is left to ask
    options: list[str]  # 0-4 short clickable answers (the page adds its own "not sure" button)
    checklist: list[ChecklistItem]  # always the five CHECKLIST_IDS, in order
    size: NotRequired[ProjectSize | None]  # absent in older, offline, or RFC-derived guides


class BrainstormTurnResult(TypedDict):
    reply: str
    rfc_markdown: str
    blueprint: BlueprintCard
    provider_used: str | None  # None when the deterministic offline fallback produced the turn
    offline: bool
    guide: BrainstormGuide
    error: str | None  # short, sanitized reason for a failed live turn
    # Absent for legacy offline results that did not request a model.
    requested_model: NotRequired[str | None]  # provider:model@effort when configured
    responding_model: NotRequired[str | None]  # model@effort, or None when unknown/no response
    retryable: NotRequired[bool]  # true when a protected draft is returned after failure
    # The Studio response adds the shared Guided recommendation for launch-ready drafts.
    recommendation: NotRequired[dict[str, Any]]


class RevisionContext(TypedDict):
    prior_rfc: str
    requested_changes: str
    failure_context: NotRequired[str | None]


class BlueprintConfirmResult(TypedDict):
    rfc_path: str  # absolute path of the written .baton/00_RFC.md
    readiness: RFCReadiness
    ready_to_launch: bool


class BrainstormScenario(TypedDict):
    id: str
    title_en: str
    title_zh: str
    prompt_en: str
    prompt_zh: str


def _scenario(scenario_id: str, title_en: str, title_zh: str, prompt_en: str, prompt_zh: str) -> BrainstormScenario:
    return {"id": scenario_id, "title_en": title_en, "title_zh": title_zh, "prompt_en": prompt_en, "prompt_zh": prompt_zh}


# Each prompt is one natural example opener the user can edit.
# Mirrored for the Studio in web/src/components/guided/brainstormScenarios.json (a test keeps them equal).
SCENARIOS: tuple[BrainstormScenario, ...] = (
    _scenario(
        "new_feature", "Ship a new feature", "交付一个新功能",
        "I want to add a button that exports the order list to a spreadsheet file.",
        "我想加一个按钮，把订单列表导出成表格文件。",
    ),
    _scenario(
        "bug_fix", "Fix a bug for good", "彻底修复一个缺陷",
        "The login page goes blank after I enter my password, and I want it fixed for good.",
        "登录页输入密码后就变成空白，我想彻底修好它。",
    ),
    _scenario(
        "refactor", "Refactor safely", "安全地重构",
        "I want to tidy up the messy payment code without changing what it does.",
        "我想把乱糟糟的支付相关代码整理一下，但不改变它的行为。",
    ),
    _scenario(
        "add_tests", "Strengthen test coverage", "加强测试覆盖",
        "I want automated tests that make sure checkout keeps working.",
        "我想加一些自动测试，保证下单流程一直能正常工作。",
    ),
    _scenario(
        "web_app", "Start a small web app", "从零搭建一个小型网页应用",
        "I want a small web page where my team can write down what they did each day.",
        "我想做一个小网页，让团队每天记下自己做了什么。",
    ),
    _scenario(
        "performance", "Make it faster", "优化性能",
        "The search page takes about five seconds to show results, and I want it much faster.",
        "搜索页要等五秒左右才出结果，我想让它快很多。",
    ),
    _scenario(
        "ui_redesign", "Redesign the interface", "界面改版",
        "I want the settings page to look cleaner and be easier to use.",
        "我想让设置页看起来更清爽、用起来更顺手。",
    ),
    _scenario(
        "dependency_upgrade", "Upgrade or migrate a dependency", "升级或迁移依赖",
        "I want to upgrade the main framework this project uses to its latest version.",
        "我想把项目用的主要框架升级到最新版本。",
    ),
    _scenario(
        "write_docs", "Write documentation", "编写文档",
        "I want a short guide that explains how to install and run this project.",
        "我想写一份简短的说明，讲清楚这个项目怎么安装和运行。",
    ),
    _scenario(
        "script_or_data", "Write a script or process data", "写脚本或处理数据",
        "I want a script that merges several spreadsheets into one summary.",
        "我想写个脚本，把几份表格合并成一份汇总。",
    ),
    _scenario(
        "not_sure", "Not sure yet, help me think it through", "还没想清楚，帮我梳理",
        "I have a rough idea but have not worked it out yet, so let us talk it through.",
        "我有个大概的想法，但还没想清楚，想先跟你聊聊。",
    ),
)

_SYSTEM_PROMPT = """You are a friendly planning partner helping the owner of this repository decide what to
build. They may not be a software engineer: use plain words and explain any technical term you need
in a few words, without talking down to them. Reply in the same language they write in (Chinese if
they write in Chinese, English if they write in English). Format your conversational reply in clean
Markdown: short paragraphs, **bold** for key terms, and `backticks` for commands and file paths.

How each turn works:
- Start with one or two sentences that restate what you understood.
- Then ask only one question. It is about the first item of the checklist below that is still
  "open". Do not ask about items that are already clear or assumed.
- If they say they are not sure or ask you to decide, pick a sensible choice yourself, say it in one
  sentence, and mark that item "assumed" so they can change it later.
- If they cannot name a verification command, or even if they say they will verify manually (such as
  opening a page in a browser) and do not want a full test suite, keep their manual verification
  steps AND propose one yourself: add a minimal, non-destructive runnable check command (prefer
  detected project commands, or a lightweight file/syntax/smoke check) in a ```bash block so the
  execution gate can launch. Every proposed verification command must be cross-platform (working in
  both Windows `cmd.exe` and POSIX shells, e.g. `python -m unittest`, `npm test`, `node --test`, or
  a single `python -c "..."` one-liner); do NOT use POSIX-only shell syntax (`if [ -f ... ]; then
  ... fi`, `test -z "$(...)"`, `ls -la`, or `| grep`). Never finish with `"question": ""` and all
  five checklist items settled unless the RFC already contains a ```bash verification command block.
- Never invent file paths. Only cite paths that appear in the project summary or that they
  mentioned; otherwise describe the area in words.
- If the request is clearly too big for one build, suggest splitting it into a few steps, write the
  RFC for only the first step, and list the later steps under Non-Goals.

The checklist has exactly five items, always in this order:
"what"   - what to build and the result they want
"who"    - who uses it or is affected by it
"scope"  - how far this build goes and what it leaves out
"limits" - what must not change (files, behaviour, libraries)
"done"   - how we know it is finished (ideally a command that proves it)
Each item has a status: "clear" (they said it), "assumed" (you chose it for them), or "open"
(not discussed yet), plus a "value": one plain sentence, or "" while it is open.

After your reply, include a fenced block that opens with ```guide and closes with ```, holding
only this JSON:
{"question": "<the one question you asked, or \"\" when nothing is left to ask>",
 "options": ["<up to 4 short answers they can click>"],
 "checklist": [{"id": "what", "status": "clear", "value": "..."}, ... all five items in order],
 "size": "small"}
Estimate the size of the current build as "small", "medium", or "large"; use null when its size is not yet clear.
Do not put an "I am not sure" option in the list; the page always offers one.

Then include the complete, updated Master RFC inside a fenced block that opens with ````rfc and
closes with ```` (four backticks), so inner ``` code blocks stay intact. Keep its section headings
in English exactly as below so the planning tools can read them.
The RFC must start with a "# <title>" line and use exactly these second-level headings, in order:
## Goals              (one summary paragraph, then one "- " bullet per deliverable)
## Constraints        ("- " bullets; when the build involves threads, background work, locks, shared git
                      state or other processes, end this section with a "### Concurrency & Boundaries"
                      subsection holding two lists: "Must guarantee:" the interleavings the code must handle,
                      and "Detect and report only:" the ones it only needs to notice and report)
## Non-Goals          ("- " bullets)
## Architecture & Deliverables  ("- " bullets; wrap file paths and modules in `backticks`)
## Verification & Acceptance Criteria  (numbered criteria, ALWAYS plus a ```bash block with at least
                      one runnable verification command once ready; required before launch)
Avoid placeholder words such as TBD or TODO; leave an item out until it is known."""

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|[。！？；\n]+")
_COMMAND_START = re.compile(
    r"\b(?:python3?|py|pytest|npm|npx|pnpm|yarn|vitest|cargo|go|make|dotnet|mvnw?|gradlew?)\b",
    re.IGNORECASE,
)
_CONSTRAINT_WORDS = re.compile(
    r"\b(?:must|only|without|keep|stdlib|standard library|never|no new|avoid)\b|必须|只能|不要|不能|保持",
    re.IGNORECASE,
)
_NON_GOAL_WORDS = re.compile(
    r"\b(?:not needed|out of scope|no need|later|non-goal|skip)\b|不需要|暂不|以后",
    re.IGNORECASE,
)
_FILE_TOKEN = re.compile(
    r"(?<![\w/`])(?:[\w.-]+/)*[\w-]+\.(?:py|pyi|ts|tsx|js|jsx|json|toml|md|css|html|go|rs|java|cs)\b"
)
_INLINE_CODE = re.compile(r"(?<!`)`([^`\s]+)`(?!`)")
_FENCE_LINE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
_RFC_OPEN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*rfc[ \t]*$", re.IGNORECASE)
_GUIDE_OPEN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*guide[ \t]*$", re.IGNORECASE)
_BULLET = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+(?P<text>\S.*)$")


PROJECT_CONTEXT_MAX_CHARS = 4000
_CONTEXT_SKIP_DIRS = frozenset({
    ".git", "node_modules", ".baton", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".idea", ".vscode", "dist", "build", ".next", ".cache", ".bootstrap-runner",
})
# Names that may hold secrets are neither listed nor read.
_SENSITIVE_NAME = re.compile(
    r"^\.env|credential|secret|password|token|\.pem$|\.key$|^id_(?:rsa|ed25519|ecdsa)", re.IGNORECASE,
)
_README_NAMES = ("README.md", "README.rst", "README.txt", "README")
_README_HEAD_LINES = 20
_README_READ_MAX_BYTES, _MAX_MANIFEST_BYTES = 65536, 2 * 1024 * 1024
# README layout markup and badge rows say little about the project; the head keeps prose lines.
_README_MARKUP_LINE = re.compile(r"^\s*(?:<|\[!\[|!\[)")
_TOP_LEVEL_LIMIT = 40
# "Not sure / you decide" replies: the item becomes an assumption, and the reply is not a requirement.
_UNSURE = re.compile(
    r"\b(?:not sure|don'?t know|you decide|up to you|no idea)\b|不确定|不知道|你定|你来定|你帮我定|随便|都行",
    re.IGNORECASE,
)
_GUIDE_VALUE_MAX = 200
_ERROR_MAX = 200
_SECRET_ENV_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)
_SECRET_TOKEN = re.compile(
    r"\b(?:(?:sk|pk|rk|gh[pousr]|xox[bap]|xapp)[-_][A-Za-z0-9_-]{8,}"
    r"|AIza[0-9A-Za-z_-]{20,}|github_pat_[A-Za-z0-9_]{20,})"
)

# The blueprint's "Change" prefill (web/src/i18n/messages.ts guided.brainstorm.editPrefill and items).
_EDIT_MESSAGE = re.compile(
    r'^(?:关于「(?P<zh>[^」]+)」，(?:调整为|我想改成)：|About "(?P<en>[^"]+)", I want to change it to:)(?P<value>.*)$',
    re.S,
)
# Older conversations are replayed in full when reconstructing offline answers.
_LEGACY_ITEM_LABELS = {
    "做什么": "what", "给谁用": "who", "做到什么程度": "scope", "不能动什么": "limits", "怎么算完成": "done",
}
_ITEM_LABELS = {
    "目标功能": "what", "目标用户": "who", "功能范围": "scope", "修改边界": "limits", "验收标准": "done",
    "What to make": "what", "Who it is for": "who", "How far this round goes": "scope",
    "What must not change": "limits", "How we know it is done": "done",
}

# Asked offline once every item is settled but the blueprint still has no command that proves the work.
_CHECK_QUESTION = {
    "zh": "还差最后一步：做完以后用哪条命令自动检查一遍？点一个最接近的就行，之后还能改。",
    "en": "One last thing: which command should check the work automatically once it is built? "
          "Pick the closest one; you can change it later.",
}
_DEFAULT_CHECK_COMMANDS = ("python -m unittest", "npm test", "pytest")

# Offline questions, one per checklist item ("what" always comes from the first message).
_OFFLINE_QUESTIONS: dict[str, dict[str, tuple[str, tuple[str, ...], str]]] = {
    # id: {lang: (question, options, assumption when the user leaves it to us)}
    "who": {
        "zh": ("这个东西主要给谁用？", ("只有我自己", "我的团队或同事", "外部用户或客户"), "先按只有你自己用来考虑"),
        "en": ("Who will mainly use this?", ("Just me", "My team or coworkers", "Outside users or customers"),
               "Plan it for you alone for now"),
    },
    "scope": {
        "zh": ("这一次先做到什么程度？", ("先做一个最小能用的版本", "一次做完整", "只做核心部分，其余以后再说"),
               "先做一个最小能用的版本"),
        "en": ("How far should this first round go?",
               ("A smallest useful version first", "The complete thing in one go", "Just the core part, the rest later"),
               "Start with a smallest useful version"),
    },
    "limits": {
        "zh": ("有没有不能动的东西？比如不能改的文件、不能加的新依赖。",
               ("不要引入新的依赖", "保持现有功能和用法不变", "没有特别的限制"), "保持现有功能和用法不变"),
        "en": ("Is there anything that must not change, such as files to leave alone or new libraries to avoid?",
               ("Do not add new libraries", "Keep existing behaviour unchanged", "No special limits"),
               "Keep existing behaviour unchanged"),
    },
    "done": {
        "zh": ("做完以后，怎么确认它真的好了？", ("跑一遍项目现有的自动测试", "加上新的自动测试来证明", "我自己打开看一眼就行"),
               "跑一遍项目现有的自动检查"),
        "en": ("Once it is built, how do we check that it really works?",
               ("Run the existing automated tests", "Add new automated tests that prove it", "I will just open it and look"),
               "Run the existing automated checks"),
    },
}


def _is_safe_repo_file(candidate: Path, repo_root: Path) -> bool:
    try:
        st = candidate.lstat()
        return (not candidate.is_symlink() and not getattr(st, "st_reparse_tag", 0)
                and candidate.resolve().is_relative_to(repo_root) and candidate.is_file())
    except (OSError, RuntimeError, ValueError):
        return False


def _read_bounded_text(path: Path, max_bytes: int) -> str | None:
    if path.stat().st_size > max_bytes:
        return None
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    return None if len(raw) > max_bytes else raw.decode("utf-8")


def _read_head(path: Path, max_lines: int) -> list[str]:
    lines: list[str] = []
    try:
        with path.open("rb") as handle:
            raw = handle.read(_README_READ_MAX_BYTES)
    except OSError:
        return []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if len(lines) >= max_lines:
            break
        if _README_MARKUP_LINE.match(line) or (not line.strip() and (not lines or not lines[-1])):
            continue
        lines.append(line.rstrip()[:200])
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


class RfcCheckHint(TypedDict):
    command: str
    source: str


def _detected_commands(repo: Path, folders: list[Path]) -> list[RfcCheckHint]:
    """Test/build commands declared in package.json scripts (root and first-level folders) and pyproject.toml."""
    try:
        repo_root = repo.resolve()
    except (OSError, RuntimeError, ValueError):
        return []

    commands: list[RfcCheckHint] = []
    for folder in [repo, *folders]:
        try:
            manifest = (folder / "package.json").resolve()
            raw = _read_bounded_text(manifest, _MAX_MANIFEST_BYTES) if manifest.is_relative_to(repo_root) else None
            if raw is None:
                continue
            scripts = json.loads(raw).get("scripts")
        except (OSError, RuntimeError, ValueError, AttributeError, RecursionError):
            continue
        prefix = "" if folder == repo else f"cd {shlex.quote(folder.name)} && "
        source = "package.json" if folder == repo else f"{folder.name}/package.json"
        for name, command in (scripts.items() if isinstance(scripts, dict) else []):
            if isinstance(name, str) and isinstance(command, str):
                commands.append({
                    "command": f"{prefix}npm run {shlex.quote(name)}",
                    "source": f"{source}: {command[:120]}",
                })
    try:
        manifest = (repo / "pyproject.toml").resolve()
        pyproject = _read_bounded_text(manifest, _MAX_MANIFEST_BYTES) if manifest.is_relative_to(repo_root) else None
        if pyproject is not None:
            if has_regression_runner(repo):
                commands.insert(0, {"command": FULL_COMMAND, "source": "scripts/run_tests_parallel.py"})
            elif "pytest" in pyproject:
                commands.append({"command": "python -m pytest", "source": "pyproject.toml"})
            elif (repo / "tests").is_dir():
                commands.append({
                    "command": "python -m unittest discover -s tests",
                    "source": "pyproject.toml, tests/",
                })
    except (OSError, RuntimeError, ValueError):
        pass
    return commands[:20]


def _visible_project_entries(repo: Path) -> list[Path]:
    entries = (entry for entry in repo.iterdir()
               if entry.name not in _CONTEXT_SKIP_DIRS and not _SENSITIVE_NAME.search(entry.name))
    return sorted(entries, key=lambda entry: entry.name.lower())


def detect_repo_check_commands(repo_path: Path) -> list[RfcCheckHint]:
    """Return up to 20 command hints with the same sources as the chat's project summary."""
    try:
        folders = [entry for entry in _visible_project_entries(repo_path) if entry.is_dir()]
    except (OSError, ValueError):
        return []

    return _detected_commands(repo_path, folders)


def project_context(repo_path: Path, *, max_chars: int = PROJECT_CONTEXT_MAX_CHARS) -> str:
    """Read-only summary for the brainstorm prompt: project name, top-level entries, README head,
    detected test/build commands. Skips dependency/tool folders and never lists or reads secret-like files.
    """
    repo = Path(repo_path)
    try:
        repo_root: Path | None = repo.resolve()
    except (OSError, RuntimeError, ValueError):
        repo_root = None
    lines = [f"Project name: {(repo_root.name if repo_root is not None else '') or repo}"]
    try:
        visible = _visible_project_entries(repo)
    except OSError:
        visible = []
    if visible:
        shown = [e.name + ("/" if e.is_dir() else "") for e in visible[:_TOP_LEVEL_LIMIT]]
        lines.append("Top-level entries: " + ", ".join(shown))
    readme = next((repo / n for n in _README_NAMES if _is_safe_repo_file(repo / n, repo_root)), None) if repo_root else None
    head = _read_head(readme, _README_HEAD_LINES) if readme is not None else []
    if head:
        lines += ["", f"{readme.name} (first lines):", *head]
    commands = _detected_commands(repo, [e for e in visible if e.is_dir()])
    if commands:
        lines += ["", "Detected test/build commands:"]
        lines.extend(f"- {hint['command']}  ({hint['source']})" for hint in commands)
    text = "\n".join(lines)
    return text if len(text) <= max_chars else text[: max(0, max_chars - 3)].rstrip() + "..."


def _offline_requested() -> bool:
    return any(os.environ.get(name, "").strip() == "1" for name in OFFLINE_ENV_VARS)


def _validate(messages: list[ChatMessage], scenario: str | None) -> BrainstormScenario | None:
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages must be a non-empty list of {role, content} objects.")
    for message in messages:
        if (
            not isinstance(message, dict)
            or message.get("role") not in ("user", "assistant")
            or not isinstance(message.get("content"), str)
        ):
            raise ValueError("Each message needs role 'user' or 'assistant' and string content.")
    if messages[-1]["role"] != "user" or not messages[-1]["content"].strip():
        raise ValueError("The conversation must end with a non-empty user message.")
    if scenario is None:
        return None
    for item in SCENARIOS:
        if item["id"] == scenario:
            return item
    raise ValueError(f"Unknown scenario {scenario!r}.")


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT.split(text) if part and part.strip()]


def _extract_command(sentence: str) -> str | None:
    """Return the verification command named in ``sentence`` (backticked or trailing), if any."""
    backticked = [token for token in re.findall(r"`([^`]+)`", sentence) if _COMMAND_START.match(token)]
    if backticked:
        return backticked[0].strip()
    if not check_rfc_readiness(sentence)["detected_commands"]:
        return None
    match = _COMMAND_START.search(sentence)
    if match is None:
        return None
    return sentence[match.start():].strip().rstrip(".;,。；，").strip() or None


class _OfflineParts(TypedDict):
    first: str
    constraints: list[str]
    non_goals: list[str]
    commands: list[str]


def _compose_offline_rfc(
    messages: list[ChatMessage], extra_commands: list[str] | None = None, audience: str | None = None,
) -> tuple[str, _OfflineParts]:
    """Synthesise the RFC from user turns only; also return how the sentences were classified.

    "Not sure / you decide" replies after the first turn are left out: they are not requirements.
    ``audience`` (who it is for) becomes its own line under Goals instead of a bare bullet.
    """
    user_turns = [m["content"].strip() for m in messages if m["role"] == "user" and m["content"].strip()]
    user_turns = user_turns[:1] + [text for text in user_turns[1:] if not _UNSURE.search(text)]
    sentences = [s for text in user_turns for s in _sentences(text)]
    if not sentences:
        sentences = user_turns or ["Untitled Draft"]
    first, rest = sentences[0], sentences[1:]
    title = first.rstrip(".!?。！？").strip() or first
    if len(title) > 80:
        title = title[:77].rstrip() + "…"

    goals: list[str] = []
    constraints: list[str] = []
    non_goals: list[str] = []
    commands: list[str] = []
    # A clicked "who" option says nothing else, so it lives only on the Audience line; typed answers stay as goals too.
    who_options = {option for langs in _OFFLINE_QUESTIONS["who"].values() for option in langs[1]}
    for sentence in rest:
        if sentence in who_options and sentence == audience:
            continue
        command = _extract_command(sentence)
        if command is not None:
            if command not in commands:
                commands.append(command)
            sentence = sentence.replace(f"`{command}`", "").replace(command, "")
            sentence = re.sub(r"\s+", " ", sentence).strip(" .;,:-`。；，")
            sentence = re.sub(r"[;,]?\s*\b(?:verify|verified|check|checked|test|tested)\s+(?:with|by|using)$", "", sentence)
            if not sentence.strip(" .;,:"):
                continue
        if _NON_GOAL_WORDS.search(sentence):
            non_goals.append(sentence)
        elif _CONSTRAINT_WORDS.search(sentence):
            constraints.append(sentence)
        else:
            goals.append(sentence)

    for command in extra_commands or []:
        if command not in commands:
            commands.append(command)

    areas: list[str] = []
    for text in sentences:
        for token in [*_INLINE_CODE.findall(text), *_FILE_TOKEN.findall(text)]:
            if token not in areas and not _COMMAND_START.match(token):
                areas.append(token)

    def bullets(items: list[str], default: str) -> list[str]:
        return [f"- {item}" for item in items] if items else [f"- {default}"]

    verification = ["1. Every goal listed above is covered by an automated check."]
    if commands:
        verification.append("2. The verification command below exits successfully.")
        verification += ["", "````bash", *commands, "````"]
    else:
        verification.append("2. The existing automated checks of the project keep passing.")

    lines = [
        f"# {title}",
        "",
        "## Goals",
        "",
        first,
        "",
        *([f"Audience: {audience}", ""] if audience else []),
        *bullets([first, *goals], first),
        "",
        "## Constraints",
        "",
        *bullets(constraints, "Keep current behaviour and public interfaces stable outside the goals above."),
        "",
        "## Non-Goals",
        "",
        *bullets(non_goals, "Changes unrelated to the goals above."),
        "",
        "## Architecture & Deliverables",
        "",
        *bullets([f"`{area}`" for area in areas], "Implementation areas are chosen during planning."),
        "",
        "## Verification & Acceptance Criteria",
        "",
        *verification,
        "",
    ]
    parts: _OfflineParts = {"first": first, "constraints": constraints, "non_goals": non_goals, "commands": commands}
    return "\n".join(lines), parts


def _offline_rfc(messages: list[ChatMessage]) -> str:
    """Synthesise the RFC from user turns only: title from the first sentence, bullets from the rest."""
    return _compose_offline_rfc(messages)[0]


def _prefers_zh(messages: list[ChatMessage], locale: str | None) -> bool:
    if isinstance(locale, str) and locale.strip().lower().startswith("zh"):
        return True
    if isinstance(locale, str) and locale.strip().lower().startswith("en"):
        return False
    latest_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    return any("\u4e00" <= ch <= "\u9fff" for ch in latest_user)


def _clip(text: str, limit: int = _GUIDE_VALUE_MAX) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _answers(messages: list[ChatMessage]) -> dict[str, str]:
    """Map checklist ids to the user reply that followed the offline question for that item.

    A "Change" message from the blueprint (``关于「目标用户」，调整为：…``) updates the named item
    instead of answering the pending question.
    """
    answers: dict[str, str] = {}
    for index, message in enumerate(messages[:-1]):
        reply = messages[index + 1]
        if message["role"] != "assistant" or reply["role"] != "user" or not reply["content"].strip():
            continue
        edit = _EDIT_MESSAGE.match(reply["content"].strip())
        label = (edit.group("zh") or edit.group("en") or "").strip() if edit else ""
        edited = _ITEM_LABELS.get(label) or _LEGACY_ITEM_LABELS.get(label)
        if edited is not None:
            if edit.group("value").strip():
                answers[edited] = edit.group("value").strip()
            continue
        for item_id, langs in _OFFLINE_QUESTIONS.items():
            if any(langs[lang][0] in message["content"] for lang in ("zh", "en")):
                answers[item_id] = reply["content"].strip()
        if any(question in message["content"] for question in _CHECK_QUESTION.values()):
            answers["check"] = reply["content"].strip()
    return answers


def _offline_checklist(parts: _OfflineParts, answers: dict[str, str], zh: bool) -> list[ChecklistItem]:
    lang = "zh" if zh else "en"
    found = {
        "what": parts["first"],
        "scope": parts["non_goals"][0] if parts["non_goals"] else "",
        "limits": parts["constraints"][0] if parts["constraints"] else "",
        "done": parts["commands"][0] if parts["commands"] else "",
    }
    checklist: list[ChecklistItem] = []
    for item_id in CHECKLIST_IDS:
        answer = answers.get(item_id)
        if answer is not None and _UNSURE.search(answer):
            checklist.append({"id": item_id, "status": "assumed", "value": _OFFLINE_QUESTIONS[item_id][lang][2]})
        elif answer is not None:
            checklist.append({"id": item_id, "status": "clear", "value": _clip(answer)})
        elif found.get(item_id):
            checklist.append({"id": item_id, "status": "clear", "value": _clip(found[item_id])})
        else:
            checklist.append({"id": item_id, "status": "open", "value": ""})
    return checklist


def _project_commands(repo_path: Path) -> list[str]:
    """Bare detected test/build commands of the repository, e.g. ``npm run test``."""
    repo = Path(repo_path)
    try:
        folders = [e for e in repo.iterdir() if e.is_dir() and e.name not in _CONTEXT_SKIP_DIRS]
    except OSError:
        folders = []
    return [hint["command"] for hint in _detected_commands(repo, sorted(folders))]


def _project_check_commands(repo_path: Path) -> list[str]:
    """Project commands the readiness checker recognises, test commands first."""
    commands = [c for c in _project_commands(repo_path) if check_rfc_readiness(c)["detected_commands"]]
    return [c for c in commands if "test" in c] + [c for c in commands if "test" not in c]


def _check_command_options(repo_path: Path) -> list[str]:
    """2-4 clickable verification commands: the project's own first, then common defaults."""
    return list(dict.fromkeys([*_project_check_commands(repo_path)[:2], *_DEFAULT_CHECK_COMMANDS]))[:4]


def _offline_turn(
    repo_path: Path,
    messages: list[ChatMessage],
    scenario: BrainstormScenario | None,
    *,
    zh: bool,
) -> tuple[str, str, BrainstormGuide]:
    """Deterministic offline turn: ``(reply, rfc_markdown, guide)`` asking about the first open item."""
    lang = "zh" if zh else "en"
    answers = _answers(messages)
    check = answers.pop("check", None)
    check_unsure = check is not None and bool(_UNSURE.search(check))
    if check is not None and not check_unsure:
        answers["done"] = check  # the command they picked or typed
    who = answers.get("who")
    audience = None if who is None else (
        f"{_OFFLINE_QUESTIONS['who'][lang][2]} (assumed)" if _UNSURE.search(who) else who
    )
    extra: list[str] = []
    if check_unsure:
        extra = _check_command_options(repo_path)[:1]  # they left it to us: take the first offered command
    elif "done" in answers:
        # They answered how to check the work; use the project's own test command when it has one.
        extra = _project_check_commands(repo_path)[:1]
    rfc_markdown, parts = _compose_offline_rfc(messages, None, audience)
    if extra and not parts["commands"]:
        rfc_markdown, parts = _compose_offline_rfc(messages, extra, audience)
    checklist = _offline_checklist(parts, answers, zh)
    if check_unsure and extra:
        checklist = [
            {"id": "done", "status": "assumed", "value": extra[0]} if item["id"] == "done" else item
            for item in checklist
        ]
    ready = check_rfc_readiness(rfc_markdown)["safe_for_overnight"]
    next_open = next((item["id"] for item in checklist if item["status"] == "open"), None)
    if next_open is not None:
        question, options = _OFFLINE_QUESTIONS[next_open][lang][0], list(_OFFLINE_QUESTIONS[next_open][lang][1])
    elif not ready and not parts["commands"]:
        # Every item is settled, but nothing can prove the work yet: ask for the command instead of claiming ready.
        question, options = _CHECK_QUESTION[lang], _check_command_options(repo_path)
    else:
        question, options = "", []

    title = rfc_markdown.splitlines()[0][2:].strip()
    follow_up = any(message["role"] == "assistant" for message in messages)
    if zh:
        lead = f"从「{scenario['title_zh']}」出发，" if scenario else ""
        reply = "好的，记下了，蓝图已更新。" if follow_up else f"{lead}我把你的想法记进了蓝图：「{title}」。"
        closing = "该问的都问完了。看看右边的蓝图，没问题就可以开工了。" if ready else "该问的都问完了，看看右边的蓝图还差什么。"
    else:
        lead = f'Starting from "{scenario["title_en"]}", ' if scenario else ""
        reply = "Got it, the blueprint is updated." if follow_up else f'{lead}I added your idea to the blueprint: "{title}".'
        closing = (
            "That covers everything I wanted to ask. Check the blueprint on the right, and start building when it reads right."
            if ready else "That covers everything I wanted to ask. The blueprint on the right shows what is still missing."
        )
    reply += f"\n\n{question or closing}"
    return reply, rfc_markdown, {"question": question, "options": options, "checklist": checklist}


def _section_lines(rfc_markdown: str) -> dict[str, list[str]]:
    """Map each lower-cased ``## `` heading to its body lines, skipping fenced code."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    fence: str | None = None
    for line in rfc_markdown.splitlines():
        fence_match = _FENCE_LINE.match(line)
        if fence is not None:
            if fence_match and fence_match.group(1).startswith(fence) and not fence_match.group(2).strip():
                fence = None
            continue
        if fence_match:
            fence = fence_match.group(1)
            continue
        if line.startswith("## "):
            current = line[3:].strip().lower()
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return sections


def _has_required_headings(rfc_markdown: str) -> bool:
    sections = _section_lines(rfc_markdown)
    return rfc_markdown.startswith("# ") and all(h.lower() in sections for h in REQUIRED_HEADINGS)


def _has_any_heading(rfc_markdown: str) -> bool:
    fence: str | None = None
    for line in rfc_markdown.splitlines():
        fence_match = _FENCE_LINE.match(line)
        if fence is not None:
            if fence_match and fence_match.group(1).startswith(fence) and not fence_match.group(2).strip():
                fence = None
            continue
        if fence_match:
            fence = fence_match.group(1)
            continue
        stripped = line.lstrip()
        if stripped.startswith("#") and stripped.lstrip("#").strip():
            return True
    return False


def _blueprint(rfc_markdown: str) -> BlueprintCard:
    readiness = check_rfc_readiness(rfc_markdown)
    sections = _section_lines(rfc_markdown)
    goal_lines = next(
        (
            lines
            for name, lines in sections.items()
            if re.sub(r"^\d+[.)\s-]+", "", name).startswith(("goal", "objective", "目标"))
        ),
        [],
    )
    paragraphs: list[str] = []
    deliverables: list[str] = []
    current: list[str] = []
    for line in [*goal_lines, ""]:
        bullet = _BULLET.match(line)
        if bullet:
            deliverables.append(bullet.group("text").strip())
        elif line.strip():
            current.append(line.strip())
            continue
        if current:
            paragraphs.append(" ".join(current))
            current = []
    summary = paragraphs[0] if paragraphs else (deliverables[0] if deliverables else "")

    body = "\n".join(line for lines in sections.values() for line in lines)
    touched: list[str] = []
    for token in _INLINE_CODE.findall(body):
        if token not in touched and not check_rfc_readiness(token)["detected_commands"]:
            touched.append(token)

    title_line = next((line for line in rfc_markdown.splitlines() if line.startswith("# ")), "# ")
    return {
        "title": title_line[2:].strip(),
        "summary": summary,
        "deliverables": deliverables,
        "touched_areas": touched,
        "verification_plan": list(readiness["detected_commands"]),
        "readiness_score": max(0, min(100, int(readiness["score"]))),
        "ready_to_launch": bool(readiness["safe_for_overnight"]),
    }


def _build_prompt(
    messages: list[ChatMessage],
    scenario: BrainstormScenario | None,
    *,
    locale: str | None = None,
    project: str | None = None,
    latest_rfc_draft: str = "",
    revision: RevisionContext | None = None,
) -> str:
    parts = [_SYSTEM_PROMPT, ""]
    if _prefers_zh(messages, locale):
        parts += ["Respond in natural Chinese (while keeping formal RFC headings in English).", ""]
    if project:
        parts += ["Project summary (read-only; you cannot open or change files):", project, ""]
    if scenario is not None:
        parts += [f"Starting scenario: {scenario['title_en']}", ""]
    if revision is not None:
        parts += [
            "Revision mode: the five checklist items below start clear. Preserve the prior blueprint "
            "and produce the revised blueprint in this turn. Do not repeat already-settled questions; "
            "ask only if a change genuinely needs clarification.",
            "Prior RFC (verbatim):", revision["prior_rfc"],
            "Requested changes (verbatim):", revision["requested_changes"],
        ]
        if revision.get("failure_context"):
            parts += ["Previous failure context (verbatim):", revision["failure_context"]]
        parts += ["Starting revision checklist:"]
        parts += [json.dumps(item, ensure_ascii=False) for item in _revision_checklist(revision)]
        parts.append("")
    if latest_rfc_draft:
        parts += [
            "Current latest RFC draft (verbatim; continue this blueprint and preserve its existing "
            "details unless the user requests a change):",
            latest_rfc_draft,
            "",
        ]
    parts.append("Conversation so far:")
    for message in messages:
        speaker = "User" if message["role"] == "user" else "You"
        parts += ["", f"[{speaker}]", message["content"].strip()]
    return "\n".join(parts) + "\n"


def _split_live_response(text: str, *, allow_custom_headings: bool = False) -> tuple[str, str]:
    """Return ``(reply, rfc_markdown)`` from a live response; ``ValueError`` when no usable RFC."""
    lines = text.replace("\r\n", "\n").split("\n")
    start = next((i for i, line in enumerate(lines) if _RFC_OPEN.match(line)), None)
    if start is None:
        raise ValueError("Live response has no fenced rfc block.")
    opener = _RFC_OPEN.match(lines[start]).group(1)
    end = None
    for i in range(len(lines) - 1, start, -1):  # last bare closing fence: inner ``` blocks survive
        match = _FENCE_LINE.match(lines[i])
        if (
            match
            and match.group(1)[0] == opener[0]
            and len(match.group(1)) >= len(opener)
            and not match.group(2).strip()
        ):
            end = i
            break
    if end is None:
        raise ValueError("Live response rfc block is not closed.")
    rfc_markdown = "\n".join(lines[start + 1:end]).strip() + "\n"
    if allow_custom_headings:
        if not _has_any_heading(rfc_markdown):
            raise ValueError("Live RFC is missing the required headings.")
    elif not _has_required_headings(rfc_markdown):
        raise ValueError("Live RFC is missing the required headings.")
    reply = "\n".join([*lines[:start], *lines[end + 1:]]).strip()
    return reply or "The blueprint below reflects our conversation so far.", rfc_markdown


def _extract_guide_block(text: str) -> tuple[str, str | None]:
    """Return ``(text without the guide block, guide block body or None)``."""
    lines = text.replace("\r\n", "\n").split("\n")
    start = None
    opener = ""
    active_fence: tuple[str, int] | None = None
    for i, line in enumerate(lines):
        if active_fence is not None:
            match = _FENCE_LINE.match(line)
            if (
                match
                and match.group(1)[0] == active_fence[0]
                and len(match.group(1)) >= active_fence[1]
                and not match.group(2).strip()
            ):
                active_fence = None
            continue
        guide_match = _GUIDE_OPEN.match(line)
        if guide_match:
            start = i
            opener = guide_match.group(1)
            break
        fence_match = _FENCE_LINE.match(line)
        if fence_match:
            active_fence = (fence_match.group(1)[0], len(fence_match.group(1)))

    if start is None:
        return text, None
    for end in range(start + 1, len(lines)):
        if _RFC_OPEN.match(lines[end]):
            # Unclosed guide block before a top-level rfc block: strip only the broken guide prefix.
            return "\n".join([*lines[:start], *lines[end:]]), None
        match = _FENCE_LINE.match(lines[end])
        if match and match.group(1)[0] == opener[0] and len(match.group(1)) >= len(opener) and not match.group(2).strip():
            return "\n".join([*lines[:start], *lines[end + 1:]]), "\n".join(lines[start + 1:end])
    # Unclosed trailing guide block: discard to end-of-text so partial JSON never leaks into the reply.
    return "\n".join(lines[:start]), None


def _parse_guide(raw: str | None) -> BrainstormGuide | None:
    """Validate a live guide block; ``None`` when it is missing or not a JSON object."""
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    question = data.get("question")
    options = data.get("options") if isinstance(data.get("options"), list) else []
    entries: dict[str, dict] = {}
    for entry in data.get("checklist") if isinstance(data.get("checklist"), list) else []:
        if isinstance(entry, dict) and entry.get("id") in CHECKLIST_IDS and entry["id"] not in entries:
            entries[entry["id"]] = entry
    checklist: list[ChecklistItem] = []
    for item_id in CHECKLIST_IDS:
        entry = entries.get(item_id, {})
        status = entry.get("status") if entry.get("status") in ("clear", "assumed") else "open"
        value = _clip(entry["value"]) if isinstance(entry.get("value"), str) else ""
        if status == "open" or not value:
            status, value = "open", ""
        checklist.append({"id": item_id, "status": status, "value": value})
    clean_options = [
        _clip(option, 80) for option in options
        if isinstance(option, str) and option.strip() and not _UNSURE.search(option)
    ]
    guide: BrainstormGuide = {
        "question": _clip(question, 300) if isinstance(question, str) else "",
        "options": clean_options[:4],
        "checklist": checklist,
    }
    if "size" in data:
        size = data["size"]
        normalized = size.strip().lower() if isinstance(size, str) else None
        guide["size"] = cast(ProjectSize, normalized) if normalized in ("small", "medium", "large") else None
    return guide


def _guide_from_rfc(rfc_markdown: str) -> BrainstormGuide:
    """Fallback guide when a live reply has no usable guide block: items with real RFC content are clear."""
    sections = _section_lines(rfc_markdown)

    def first_bullet(name: str) -> str:
        for line in sections.get(name.lower(), []):
            bullet = _BULLET.match(line)
            if bullet:
                return bullet.group("text").strip()
        return ""

    commands = check_rfc_readiness(rfc_markdown)["detected_commands"]
    title = next((line[2:].strip() for line in rfc_markdown.splitlines() if line.startswith("# ")), "")
    found = {
        "what": title or first_bullet("Goals"),
        "who": "",
        "scope": first_bullet("Non-Goals"),
        "limits": first_bullet("Constraints"),
        "done": commands[0] if commands else "",
    }
    checklist: list[ChecklistItem] = [
        {"id": item_id, "status": "clear", "value": _clip(found[item_id])} if found[item_id]
        else {"id": item_id, "status": "open", "value": ""}
        for item_id in CHECKLIST_IDS
    ]
    return {"question": "", "options": [], "checklist": checklist}


def _revision_checklist(revision: RevisionContext) -> list[ChecklistItem]:
    """Seed settled items from the prior blueprint and the explicit revision request."""
    prior_rfc = revision["prior_rfc"]
    derived = {item["id"]: item["value"] for item in _guide_from_rfc(prior_rfc)["checklist"]}
    goals = _section_lines(prior_rfc).get("goals", [])
    audience = next((line.split(":", 1)[1].strip() for line in goals if line.lower().startswith("audience:")), "")
    values = {
        "what": revision["requested_changes"],
        "who": audience or "Audience of the prior RFC",
        "scope": derived["scope"] or "Scope of the prior RFC",
        "limits": derived["limits"] or "Constraints of the prior RFC",
        "done": derived["done"] or "Acceptance criteria of the prior RFC",
    }
    return [{"id": item_id, "status": "clear", "value": _clip(values[item_id])} for item_id in CHECKLIST_IDS]


def _revision_guide(revision: RevisionContext, guide: BrainstormGuide | None = None) -> BrainstormGuide:
    seeded = {item["id"]: item for item in _revision_checklist(revision)}
    if guide is None:
        return {"question": "", "options": [], "checklist": list(seeded.values())}
    guide["checklist"] = [
        item if item["status"] != "open" else seeded[item["id"]] for item in guide["checklist"]
    ]
    return guide


def auto_select_l0_model(
    readiness: ReadinessSnapshot, *, models: Sequence[ModelCatalogEntry] = BUNDLED_MODELS,
) -> str | None:
    """Return the strongest catalogued ready L0 choice as ``provider:model@effort``.

    Each recommendation's representative model resolves through the provider's own confirmed line, so a
    ready provider can move to a successor its catalog lists while feed-only suggestions are ignored.
    Readiness is provider-level; pass the current filtered catalog to exclude models a provider
    no longer offers. Unknown providers or an empty catalog do not create an invented model.
    """
    ready = list(dict.fromkeys(
        item.provider_id for item in readiness.providers if item.provider_ready and item.credential_ready
    ))
    for recommendation in TIER_RECOMMENDATIONS["L0"]:
        for provider in recommendation["providers"]:
            if provider not in ready:
                continue
            model = latest_in_line(provider, recommendation["model"], models)
            if any(entry["id"] == model and is_auto_adoptable(provider, entry) for entry in models):
                return normalize_spec(provider, model, recommendation["effort"], models)["spec"]
    known_ready = [provider for provider in ready if any(is_auto_adoptable(provider, model) for model in models)]
    choice = recommend_role_assignment("brainstorm_and_final_gate", known_ready, models)
    if choice is None or not choice["model"]:
        return None
    return normalize_spec(choice["provider"], choice["model"], choice["effort"], models)["spec"]


def _safe_error(exc: BaseException, credentials_path: Path | None = None) -> str:
    """A short, single-line reason for a live failure, with secret values masked."""
    from . import credentials

    text = str(exc).strip() or type(exc).__name__
    secrets: set[str] = {
        value for name, value in os.environ.items()
        if _SECRET_ENV_NAME.search(name) and len(value) >= 6
    }
    try:
        cred_path = credentials.default_credentials_path(credentials_path)
        local = credentials._read_local_credentials(cred_path)
        secrets.update(value for value in local.values() if value)
        doc = credentials._read_credential_document(cred_path)
        secrets.update(
            value for value in doc.values()
            if isinstance(value, str) and value and "\0" not in value
        )
    except Exception:
        pass
    if secrets:
        pattern = re.compile("|".join(re.escape(secret) for secret in sorted(secrets, key=len, reverse=True)))
        text = pattern.sub("***", text)
    text = _SECRET_TOKEN.sub("***", text)
    return _clip(text, _ERROR_MAX)


def _provider_dispatch(
    cfg: BatonConfig, model_overrides: dict[str, str] | None = None, *,
    provider_ready: Callable[[str], bool] | None = None, credentials_path: Path | None = None,
) -> BrainstormDispatch | None:
    """Choose a ready role and report the actual target after its configured fallbacks."""
    from .credentials import probe_role_or_provider
    from .engine import _panel_read_only_provider
    from .panel_isolation import read_only_cli_flags

    l0_role = "brainstorm_and_final_gate"
    groups: list[list[tuple[ProviderConfig, str]]] = []

    def add_group(provider: ProviderConfig | None, model: str, fallbacks: list[FallbackTarget]) -> None:
        targets: list[tuple[ProviderConfig, str]] = []
        if provider is not None:
            targets.append((provider, model))
        for fallback in fallbacks:
            candidate = cfg.providers.get(fallback.provider)
            if candidate is not None and (candidate.name, fallback.model) not in [
                (p.name, m) for p, m in targets
            ]:
                targets.append((candidate, fallback.model))
        if targets:
            groups.append(targets)

    if model_overrides and l0_role in model_overrides and l0_role in cfg.roles:
        try:
            chosen_role, chosen_provider = cfg.resolve_role(l0_role, model_overrides)
        except KeyError:
            pass
        else:
            add_group(chosen_provider, chosen_role.model, chosen_role.fallback)

    preferred = ("brainstorm_and_final_gate", "tactical_planner", "milestone_reviewer", "critical_executor")
    for role_name in dict.fromkeys((*preferred, *cfg.roles)):
        role = cfg.roles.get(role_name)
        if role is not None:
            add_group(cfg.providers.get(role.provider), role.model, role.fallback)

    readiness: dict[str, bool] = {}
    invoke = partial(_invoke, credentials_path=credentials_path) if credentials_path is not None else _invoke

    def ready(provider: ProviderConfig) -> bool:
        if provider.name not in readiness:
            readiness[provider.name] = provider_ready(provider.name) if provider_ready is not None else bool(
                probe_role_or_provider(cfg, provider=provider.name, credentials_path=credentials_path)["ok"]
            )
        return readiness[provider.name]

    for targets in groups:
        for index, (provider, _model) in enumerate(targets):
            if not ready(provider):
                continue

            def run(prompt: str, remaining: list[tuple[ProviderConfig, str]] = targets[index:]) -> tuple[str, str, str]:
                last_error: Exception | None = None
                for target, model in remaining:
                    if not ready(target):
                        continue
                    try:
                        # These calls only return text; keep CLIs from writing or running commands.
                        read_only = _panel_read_only_provider(target, read_only_cli_flags(target))
                        provider_used, text = invoke(cfg, read_only, model, prompt)
                        return provider_used, model, text
                    except Exception as exc:  # noqa: BLE001 - try the role's explicitly configured fallbacks
                        last_error = exc
                assert last_error is not None  # the first target was already checked as ready
                raise last_error

            return run
    return None


def _invoke(
    cfg: BatonConfig, provider: ProviderConfig, model: str, prompt: str, *, credentials_path: Path | None = None,
) -> tuple[str, str]:
    """Run one prompt through the engine's provider path inside a throwaway directory.

    Coding-agent CLIs run with write permissions in their ``cwd``, so the repository is never
    their working directory: whatever the agent writes is discarded with the temp dir.
    """
    from .cli_runner import invoke_provider

    transport_model, effort = model, None
    if provider.type == "http":
        transport_model, _, effort_suffix = model.partition("@")
        effort = effort_suffix or None
    with tempfile.TemporaryDirectory(prefix="vibebaton-brainstorm-") as tmp:
        workspace = Path(tmp) / "workspace"
        workspace.mkdir()
        result = asyncio.run(invoke_provider(
            provider,
            model=transport_model,
            effort=effort,
            prompt=prompt,
            cwd=workspace,
            prompt_file=Path(tmp) / "prompt.md",
            output_file=Path(tmp) / "out.json",
            credentials_path=credentials_path,
            pricing_settings=cfg.pricing,
            default_stall_timeout=cfg.daemon.default_stall_timeout_sec,
            default_hard_timeout=cfg.daemon.default_hard_timeout_sec,
        ))
    if result.status != "ok":
        raise RuntimeError(f"{provider.name} returned {result.status}: {result.failure_excerpt(200)}")
    return provider.name, result.text


def propose_criterion_bindings(
    cfg: BatonConfig | None, rfc_text: str, *, model_overrides: dict[str, str] | None = None,
    dispatch: Callable[[str], tuple[str, str] | tuple[str, str, str] | None] | None = None,
) -> dict[str, Any]:
    """Suggest RFC verification commands for numbered criteria and return the manual choices in every outcome."""
    criteria = acceptance_criteria(rfc_text)
    commands = extract_verification_commands(rfc_text)
    result: dict[str, Any] = {
        "criteria": criteria, "commands": commands, "bindings": [],
        "status": "unavailable", "model": None, "error": None,
    }
    if not criteria:
        return {**result, "status": "no_criteria"}
    if not commands:
        return {**result, "status": "no_commands"}
    if _offline_requested() or cfg is None:
        return result

    try:
        runner = dispatch if dispatch is not None else _provider_dispatch(cfg, model_overrides)
        if runner is None:
            return result
        prompt = (
            "Suggest bindings between numbered acceptance criteria and the verification commands that check them.\n"
            'Return only JSON of the form {"bindings":[{"criterion_index":1,"gate_commands":["command"]}]}.\n'
            "Copy commands exactly from the verification commands below. Omit a criterion without a relevant command.\n\n"
            f"Acceptance criteria:\n{json.dumps(criteria, ensure_ascii=False)}\n\n"
            f"Verification commands:\n{json.dumps(commands, ensure_ascii=False)}\n"
        )
        response = runner(prompt)
        if response is None:
            return result
        if len(response) == 2:
            _, text = response
        else:
            provider, model, text = response
            result["model"] = f"{provider}:{model}"
        try:
            raw = extract_json_object(text).get("bindings")
        except SchemaValidationError as exc:
            raise ValueError("The provider did not return a valid JSON binding object.") from exc
        if not isinstance(raw, list):
            raise ValueError("The provider response must include a bindings list.")

        counts = Counter(criterion["index"] for criterion in criteria)
        unique = {criterion["index"]: criterion["text"] for criterion in criteria if counts[criterion["index"]] == 1}
        allowed = set(commands)
        bindings = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            index = row.get("criterion_index")
            if type(index) is not int or index not in unique:
                continue
            proposal = CriterionBinding.from_plan_dict({**row, "criterion_text": unique[index]})
            if proposal is None:
                continue
            matched = [command for command in proposal.gate_commands if command in allowed]
            if matched:
                bindings.append({"criterion_index": index, "criterion_text": unique.pop(index),
                                 "gate_commands": matched, "source": "model_proposed"})
        return {**result, "status": "proposed", "bindings": bindings}
    except Exception as exc:
        return {**result, "status": "failed", "error": _safe_error(exc)}


def brainstorm_turn(
    repo_path: Path,
    messages: list[ChatMessage],
    scenario: str | None = None,
    cfg: BatonConfig | None = None,
    *,
    dispatch: BrainstormDispatch | None = None,
    locale: str | None = None,
    model_overrides: dict[str, str] | None = None,
    latest_rfc_draft: str = "",
    has_online_draft: bool = False,
    revision: RevisionContext | None = None,
) -> BrainstormTurnResult:
    """Run one brainstorm turn and return the reply, a full RFC draft and its Blueprint Card.

    Contract:
    - ``messages`` is the full conversation so far (oldest first) and must end with a ``user``
      message; empty/invalid conversations or an unknown ``scenario`` id -> ``ValueError``.
    - Live dispatch returns ``(provider, model, text)`` or the legacy ``(provider, text)``. The
      result identifies the requested model and actual provider; ``responding_model`` is None
      when a legacy runner did not identify it. Configured fallback targets report the target that
      actually produced the response. The prompt includes any ``latest_rfc_draft`` verbatim.
    - A ``revision`` supplies the prior RFC, requested changes and optional failure context;
      its five checklist items start clear and the prompt requests a revised draft in one turn.
    - If ``has_online_draft`` is true, ``latest_rfc_draft`` must be nonblank. An unavailable or
      invalid live response returns it unchanged, with a sanitized ``error`` and ``retryable=True``;
      no offline template replaces it. A failed revision preserves its latest draft or prior RFC.
    - Without a protected draft, unavailable/failed live dispatch uses the existing deterministic
      offline composer. Its legacy result shape is unchanged when no model was requested.
    - A new live RFC has the required headings. A protected draft is returned verbatim, even if the
      owner edited its format. The Blueprint Card is always computed from the returned text.
    - Never writes to the repository; ``confirm_blueprint`` persists the draft.
    """
    chosen = _validate(messages, scenario)
    if not isinstance(latest_rfc_draft, str) or not isinstance(has_online_draft, bool):
        raise ValueError("latest_rfc_draft must be a string and has_online_draft must be a boolean.")
    if has_online_draft and not latest_rfc_draft.strip():
        raise ValueError("has_online_draft requires a non-empty latest_rfc_draft.")
    if revision is not None and (
        not isinstance(revision, dict)
        or not isinstance(revision.get("prior_rfc"), str)
        or not revision["prior_rfc"].strip()
        or not isinstance(revision.get("requested_changes"), str)
        or not revision["requested_changes"].strip()
        or (revision.get("failure_context") is not None and not isinstance(revision["failure_context"], str))
    ):
        raise ValueError("revision requires a prior_rfc, requested_changes and optional string failure_context.")

    l0_role = "brainstorm_and_final_gate"
    requested_model: str | None = None
    if model_overrides and l0_role in model_overrides:
        requested_model = model_overrides[l0_role].strip() or None
    elif cfg is not None and l0_role in cfg.roles:
        role = cfg.roles[l0_role]
        requested_model = f"{role.provider}:{role.model}"
    error: str | None = None
    if not _offline_requested():
        try:
            if dispatch is None and cfg is not None:
                dispatch = _provider_dispatch(cfg, model_overrides)
            if dispatch is not None:
                prompt = _build_prompt(
                    messages, chosen, locale=locale, project=project_context(repo_path),
                    latest_rfc_draft=latest_rfc_draft, revision=revision,
                )
                response = dispatch(prompt)
                if len(response) == 2:
                    provider_used, text = response
                    responding_model = None
                else:
                    provider_used, responding_model, text = response
                if not isinstance(provider_used, str) or not isinstance(text, str) or (
                    responding_model is not None and not isinstance(responding_model, str)
                ):
                    raise ValueError("Live dispatcher returned an invalid provider, model or response.")
                allow_custom_headings = revision is not None or (
                    bool(latest_rfc_draft.strip()) and not _has_required_headings(latest_rfc_draft)
                )
                text, guide_block = _extract_guide_block(text)
                reply, rfc_markdown = _split_live_response(text, allow_custom_headings=allow_custom_headings)
                guide = _parse_guide(guide_block)
                blueprint = _blueprint(rfc_markdown)
                resolved_guide = (
                    _revision_guide(revision, guide)
                    if revision is not None
                    else (guide or _guide_from_rfc(rfc_markdown))
                )
                if (
                    not blueprint["ready_to_launch"]
                    and not blueprint["verification_plan"]
                    and not resolved_guide["question"]
                    and all(item["status"] != "open" for item in resolved_guide["checklist"])
                ):
                    lang = "zh" if _prefers_zh(messages, locale) else "en"
                    check_q = _CHECK_QUESTION[lang]
                    resolved_guide = {
                        **resolved_guide,
                        "question": check_q,
                        "options": _check_command_options(repo_path),
                    }
                    if check_q not in reply:
                        reply = f"{reply.rstrip()}\n\n{check_q}" if reply.strip() else check_q
                return {
                    "reply": reply,
                    "rfc_markdown": rfc_markdown,
                    "blueprint": blueprint,
                    "provider_used": provider_used,
                    "requested_model": requested_model,
                    "responding_model": responding_model,
                    "offline": False,
                    "guide": resolved_guide,
                    "error": None,
                }
        except Exception as exc:  # noqa: BLE001 - a live failure must remain visible and preserve drafts
            error = _safe_error(exc)

    protected_draft = (
        latest_rfc_draft if has_online_draft or (revision is not None and latest_rfc_draft.strip())
        else revision["prior_rfc"] if revision is not None else ""
    )
    if protected_draft:
        error = error or "No online model is available for this turn."
        reply = (
            "在线模型暂时不可用，已保留原蓝图，请重试。" if _prefers_zh(messages, locale)
            else "The online model did not respond. The previous blueprint is unchanged; please retry."
        )
        return {
            "reply": reply,
            "rfc_markdown": protected_draft,
            "blueprint": _blueprint(protected_draft),
            "provider_used": None,
            "requested_model": requested_model,
            "responding_model": None,
            "offline": False,
            "guide": _revision_guide(revision) if revision is not None else _guide_from_rfc(protected_draft),
            "error": error,
            "retryable": True,
        }

    reply, rfc_markdown, guide = _offline_turn(repo_path, messages, chosen, zh=_prefers_zh(messages, locale))
    result: BrainstormTurnResult = {
        "reply": reply,
        "rfc_markdown": rfc_markdown,
        "blueprint": _blueprint(rfc_markdown),
        "provider_used": None,
        "offline": True,
        "guide": guide,
        "error": error,
    }
    if requested_model is not None or latest_rfc_draft:
        result["requested_model"] = requested_model
        result["responding_model"] = None
    return result


def confirm_blueprint(
    repo_path: Path,
    rfc_markdown: str,
    cfg: BatonConfig | None = None,
) -> BlueprintConfirmResult:
    """Atomically write ``rfc_markdown`` to ``<repo>/.baton/00_RFC.md`` and score it.

    Contract:
    - ``repo_path`` that is not a directory, or blank ``rfc_markdown`` -> ``ValueError`` and
      nothing is written.
    - Creates ``.baton/`` when needed, writes UTF-8 with LF line endings through a temp file and
      ``os.replace`` (no temp file survives), returns the absolute ``rfc_path``,
      ``readiness = check_rfc_readiness(rfc_markdown)`` and
      ``ready_to_launch = readiness["safe_for_overnight"]``.
    """
    raw_repo = Path(repo_path)
    if not raw_repo.is_dir():
        raise ValueError(f"Repository path is not a directory: {raw_repo}")
    if not isinstance(rfc_markdown, str) or not rfc_markdown.strip():
        raise ValueError("rfc_markdown must be non-blank text.")
    repo = raw_repo.resolve()
    baton_dir = repo / ".baton"
    if (
        baton_dir.is_symlink()
        or os.path.normcase(str(baton_dir.resolve())) != os.path.normcase(str(baton_dir))
        or not baton_dir.resolve().is_relative_to(repo)
    ):
        raise ValueError("The .baton directory must stay inside the repository without symlinks.")
    target = repo / RFC_RELATIVE_PATH
    if (
        target.is_symlink()
        or os.path.normcase(str(target.resolve())) != os.path.normcase(str(target))
        or not target.resolve().is_relative_to(repo)
    ):
        raise ValueError("The RFC target path must not be a symlink or escape the repository.")
    text = rfc_markdown.replace("\r\n", "\n").replace("\r", "\n")
    baton_dir.mkdir(parents=True, exist_ok=True)
    if baton_dir.is_symlink() or target.is_symlink():
        raise ValueError("The RFC target path must not be a symlink.")
    fd, tmp_name = tempfile.mkstemp(prefix=".00_RFC.", suffix=".tmp", dir=baton_dir)
    try:
        with open(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        if target.is_symlink() or os.path.normcase(str(target.resolve())) != os.path.normcase(str(target)):
            raise ValueError("The RFC target path must not be a symlink.")
        atomic_replace(tmp_name, target)
    except BaseException:
        suppress_unlink(tmp_name)
        raise
    readiness = check_rfc_readiness(text)
    return {
        "rfc_path": str(target),
        "readiness": readiness,
        "ready_to_launch": readiness["safe_for_overnight"],
    }
