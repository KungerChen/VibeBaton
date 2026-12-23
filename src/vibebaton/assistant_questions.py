"""AskUser question proposal validation and plain-text assistant log formatting."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, TypedDict
from uuid import uuid4

if TYPE_CHECKING:
    from .assistant import TurnState


MIN_QUESTIONS = 1
MAX_QUESTIONS = 4
MIN_OPTIONS = 2
MAX_OPTIONS = 6
MAX_PROMPT_CHARS = 300
MAX_LABEL_CHARS = 60
MAX_DESCRIPTION_CHARS = 120
_GROUP_ID_CHARS = 12
_FENCE_RE = re.compile(r"`{3,}|~{3,}")
_URL_RE = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|(?<![a-z0-9])//[^\s/]+|www\."
    r"|(?<![a-z0-9])(?:javascript|vbscript):\s*\S"
    r"|(?<![a-z0-9])(?:http|https|ftp|ftps|ws|wss|mailto|tel|sms|facetime|facetime-audio|skype|sip|sips|xmpp|file|blob|about|urn|magnet|geo|callto|intent|news|irc|ircs):\S"
    r"|(?<![a-z0-9])[a-z][a-z0-9+.-]*-(?:call|phone|sms|tel):\+[0-9][0-9().-]*"
    r"|(?<![a-z0-9])[a-z][a-z0-9+.-]{1,20}:(?:[^\s@]+@[^\s@]+\.[^\s@]+|/\S|[^\s?]+\?[a-z0-9_.-]+=|[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?::\d+)?(?:/\S*)?))",
    re.IGNORECASE,
)
_DATA_PREFIX_RE = re.compile(r"(?<![a-z0-9])data:", re.IGNORECASE)
_MIME_TOKEN = r"[!#$%&'*+\-.^_`{|}~0-9A-Za-z]+"
_MEDIA_TYPE_RE = re.compile(rf"{_MIME_TOKEN}/{_MIME_TOKEN}")
_DATA_PARAM_RE = re.compile(rf'{_MIME_TOKEN}=(?:{_MIME_TOKEN}|"(?:\\.|[^"\\])*")')


def _is_data_url_header(parts: list[str]) -> bool:
    head, params = parts[0], parts[1:]
    if not head and not params:
        return True
    if head and not _MEDIA_TYPE_RE.fullmatch(head):
        return False
    for index, param in enumerate(params):
        if param.lower() == "base64" and index == len(params) - 1:
            continue
        if not _DATA_PARAM_RE.fullmatch(param):
            return False
    return True


def _scan_data_header(rest: str) -> list[str] | None:
    parts: list[str] = []
    start = 0
    in_quotes = False
    escaped = False
    for idx, ch in enumerate(rest):
        if in_quotes:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quotes = False
        elif ch == '"':
            in_quotes = True
        elif ch == ";":
            parts.append(rest[start:idx].strip())
            start = idx + 1
        elif ch == ",":
            parts.append(rest[start:idx].strip())
            return parts
    return None


def _has_url(value: str) -> bool:
    if _URL_RE.search(value):
        return True
    for match in _DATA_PREFIX_RE.finditer(value):
        rest = value[match.end():]
        if not rest:
            continue
        if not rest[0].isspace():
            return True
        parts = _scan_data_header(rest)
        if parts is not None and _is_data_url_header(parts):
            return True
    return False
_CONTROL_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp"}
_TOP_LEVEL_FIELDS = frozenset({"questions"})
_QUESTION_FIELDS = frozenset({"id", "prompt", "options", "allow_custom"})
_OPTION_FIELDS = frozenset({"id", "label", "description", "recommended"})


class InvalidQuestion(ValueError):
    """An AskUser proposal refusal with a stable reason for the caller."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class QuestionOption(TypedDict, total=False):
    id: str
    label: str
    description: str
    recommended: bool


class QuestionItem(TypedDict):
    id: str
    prompt: str
    options: list[QuestionOption]
    allow_custom: bool


class QuestionPayload(TypedDict):
    question_group_id: str
    questions: list[QuestionItem]
    workspace_path: str
    workspace_generation: int


def _mapping(value: object, allowed: frozenset[str], scope: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise InvalidQuestion(f"{scope} must be a JSON object")
    for key in value:
        if not isinstance(key, str) or key not in allowed:
            raise InvalidQuestion(f"{scope} contains unsupported field {key!r}")
    return value


def _text(value: object, field: str, maximum: int, *, multiline: bool = False) -> str:
    if not isinstance(value, str):
        raise InvalidQuestion(f"{field} must be text")
    if not value.strip() or len(value) > maximum:
        raise InvalidQuestion(f"{field} must contain 1 to {maximum} characters")
    for char in value:
        if multiline and char in ("\n", "\t"):
            continue
        if unicodedata.category(char) in _CONTROL_CATEGORIES:
            raise InvalidQuestion(f"{field} must be {'plain' if multiline else 'single-line plain'} text")
    if _FENCE_RE.search(value):
        raise InvalidQuestion(f"{field} must not contain code fences")
    if _has_url(value):
        raise InvalidQuestion(f"{field} must not contain URLs")
    return value


def _description(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise InvalidQuestion(f"{field} must be text")
    if len(value) > MAX_DESCRIPTION_CHARS:
        raise InvalidQuestion(f"{field} must contain at most {MAX_DESCRIPTION_CHARS} characters")
    if any(unicodedata.category(char) in _CONTROL_CATEGORIES for char in value):
        raise InvalidQuestion(f"{field} must be single-line plain text")
    if _FENCE_RE.search(value):
        raise InvalidQuestion(f"{field} must not contain code fences")
    if _has_url(value):
        raise InvalidQuestion(f"{field} must not contain URLs")
    return value


def _canonical_id(item: Mapping[str, object], key: str, expected: str, field: str) -> str:
    if key not in item:
        raise InvalidQuestion(f"{field} is required")
    if item[key] != expected:
        raise InvalidQuestion(f"{field} must be {expected}")
    return expected


def _option(value: object, question_index: int, index: int) -> QuestionOption:
    prefix = f"questions[{question_index - 1}].options[{index - 1}]"
    item = _mapping(value, _OPTION_FIELDS, prefix)
    option_id = _canonical_id(item, "id", f"opt_{index}", f"{prefix}.id")
    if "label" not in item:
        raise InvalidQuestion(f"{prefix}.label is required")
    label = _text(item["label"], f"{prefix}.label", MAX_LABEL_CHARS)
    option: QuestionOption = {"id": option_id, "label": label}
    if "description" in item:
        option["description"] = _description(item["description"], f"{prefix}.description")
    if "recommended" in item:
        recommended = item["recommended"]
        if type(recommended) is not bool:
            raise InvalidQuestion(f"{prefix}.recommended must be a boolean")
        option["recommended"] = recommended
    return option


def _question(value: object, index: int) -> QuestionItem:
    prefix = f"questions[{index - 1}]"
    item = _mapping(value, _QUESTION_FIELDS, prefix)
    question_id = _canonical_id(item, "id", f"q_{index}", f"{prefix}.id")
    if "prompt" not in item:
        raise InvalidQuestion(f"{prefix}.prompt is required")
    prompt = _text(item["prompt"], f"{prefix}.prompt", MAX_PROMPT_CHARS, multiline=True)
    raw_options = item.get("options")
    if not isinstance(raw_options, Sequence) or isinstance(raw_options, (str, bytes, bytearray)):
        raise InvalidQuestion(f"{prefix}.options must be a list")
    if not MIN_OPTIONS <= len(raw_options) <= MAX_OPTIONS:
        raise InvalidQuestion(f"{prefix}.options must contain {MIN_OPTIONS} to {MAX_OPTIONS} items")
    options = [
        _option(raw_option, index, option_index)
        for option_index, raw_option in enumerate(raw_options, 1)
    ]
    if sum(1 for option in options if option.get("recommended") is True) > 1:
        raise InvalidQuestion(f"{prefix}.options may mark at most one option as recommended")
    allow_custom = item.get("allow_custom", True)
    if type(allow_custom) is not bool:
        raise InvalidQuestion(f"{prefix}.allow_custom must be a boolean")
    return {
        "id": question_id,
        "prompt": prompt,
        "options": options,
        "allow_custom": allow_custom,
    }


def propose_question(raw: object, turn: TurnState) -> QuestionPayload:
    """Validate model-supplied AskUser content and attach server-owned fields."""
    payload = _mapping(raw, _TOP_LEVEL_FIELDS, "question proposal")
    if "questions" not in payload:
        raise InvalidQuestion("questions is required")
    raw_questions = payload["questions"]
    if not isinstance(raw_questions, Sequence) or isinstance(raw_questions, (str, bytes, bytearray)):
        raise InvalidQuestion("questions must be a list")
    if not MIN_QUESTIONS <= len(raw_questions) <= MAX_QUESTIONS:
        raise InvalidQuestion(f"questions must contain {MIN_QUESTIONS} to {MAX_QUESTIONS} items")
    questions = [_question(item, index) for index, item in enumerate(raw_questions, 1)]
    return {
        "question_group_id": uuid4().hex[:_GROUP_ID_CHARS],
        "questions": questions,
        "workspace_path": str(turn.workspace_path),
        "workspace_generation": turn.workspace_generation,
    }


def question_instructions(action_fences: bool) -> str:
    """Return prompt guidance for AskUser questions on either channel."""
    if action_fences:
        # These channels get no JSON schema and no second try, so the prompt has to show the exact shape.
        return (
            "Ask once with this object in a vibebaton-action fence; no cards or auto-navigation.\n"
            '{"questions":[{"id":"q_1","prompt":"...","options":[{"id":"opt_1","label":"...","description":"...",'
            '"recommended":true},{"id":"opt_2","label":"..."}],"allow_custom":true}]}\n'
            f"Use {MIN_QUESTIONS}-{MAX_QUESTIONS} questions with {MIN_OPTIONS}-{MAX_OPTIONS} options each and no other "
            "fields. Number ids in order from q_1, and from opt_1 in every question. description, recommended and "
            "allow_custom are optional; recommend at most one option per question. Write plain text without URLs: "
            f"prompt up to {MAX_PROMPT_CHARS} characters, label {MAX_LABEL_CHARS}, description {MAX_DESCRIPTION_CHARS}."
        )
    return "Use ask_user once for 1-4 plain-text questions (2-6 options each); no cards or auto-navigation."


def format_question_log_text(payload: Mapping[str, object]) -> str:
    """Render a question payload as plain assistant text for chat logs."""
    questions = payload.get("questions")
    if not isinstance(questions, Sequence) or isinstance(questions, (str, bytes, bytearray)):
        return ""
    blocks: list[str] = []
    for question_index, raw_question in enumerate(questions, 1):
        if not isinstance(raw_question, Mapping):
            continue
        prompt = raw_question.get("prompt")
        if not isinstance(prompt, str):
            continue
        lines = [f"Question {question_index}: {prompt}"]
        raw_options = raw_question.get("options")
        if isinstance(raw_options, Sequence) and not isinstance(raw_options, (str, bytes, bytearray)):
            for option_index, raw_option in enumerate(raw_options, 1):
                if not isinstance(raw_option, Mapping):
                    continue
                label = raw_option.get("label")
                if not isinstance(label, str):
                    continue
                line = f"{option_index}. {label}"
                description = raw_option.get("description")
                if isinstance(description, str) and description:
                    line += f" - {description}"
                if raw_option.get("recommended") is True:
                    line += " [Recommended]"
                lines.append(line)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
