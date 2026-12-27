"""Local Studio assistant persona and its JSON representation."""

from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, TypedDict, cast, get_args

from .assistant_config import _write_atomic_text


BuiltinAvatar = Literal["default", "robot", "spark", "compass", "book", "baton", "vivi"]
PersonalityPreset = Literal[
    "concise_engineer", "rigorous_architect", "warm_companion", "candid_partner", "terse_operator", "patient_mentor",
]
TraitLevel = Literal["less", "more"]
TRAITS = ("warmth", "detail", "lists", "emoji")
BUILTIN_AVATARS = get_args(BuiltinAvatar)
PERSONALITY_PRESETS = get_args(PersonalityPreset)

_CONTROL_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp"}
_MARK_CATEGORIES = {"Mc", "Me", "Mn"}
_REGIONAL_INDICATORS = re.compile(r"[\U0001f1e6-\U0001f1ff]{1,2}")
_TAG_FLAG = re.compile(r"\U0001f3f4[\U000e0020-\U000e007e]+\U000e007f")
# Extended_Pictographic ranges for emoji ZWJ sequences (UAX #29, GB11).
# Python's standard re module has no Unicode property escapes.
_EXTENDED_PICTOGRAPHIC = re.compile(
    r"[\u00a9\u00ae\u203c\u2049\u2122\u2139\u2194-\u2199\u21a9-\u21aa\u231a-\u231b\u2328\u23cf\u23e9-\u23f3"
    r"\u23f8-\u23fa\u24c2\u25aa-\u25ab\u25b6\u25c0\u25fb-\u25fe\u2600-\u2604\u260e\u2611\u2614-\u2615\u2618"
    r"\u261d\u2620\u2622-\u2623\u2626\u262a\u262e-\u262f\u2638-\u263a\u2640\u2642\u2648-\u2653\u265f-\u2660"
    r"\u2663\u2665-\u2666\u2668\u267b\u267e-\u267f\u2692-\u2697\u2699\u269b-\u269c\u26a0-\u26a1\u26a7"
    r"\u26aa-\u26ab\u26b0-\u26b1\u26bd-\u26be\u26c4-\u26c5\u26c8\u26ce-\u26cf\u26d1\u26d3-\u26d4"
    r"\u26e9-\u26ea\u26f0-\u26f5\u26f7-\u26fa\u26fd\u2702\u2705\u2708-\u270d\u270f\u2712\u2714\u2716\u271d"
    r"\u2721\u2728\u2733-\u2734\u2744\u2747\u274c\u274e\u2753-\u2755\u2757\u2763-\u2764\u2795-\u2797\u27a1"
    r"\u27b0\u27bf\u2934-\u2935\u2b05-\u2b07\u2b1b-\u2b1c\u2b50\u2b55\u3030\u303d\u3297\u3299\U0001f004"
    r"\U0001f02c-\U0001f02f\U0001f094-\U0001f09f\U0001f0af-\U0001f0b0\U0001f0c0\U0001f0cf-\U0001f0d0"
    r"\U0001f0f6-\U0001f0ff\U0001f170-\U0001f171\U0001f17e-\U0001f17f\U0001f18e\U0001f191-\U0001f19a"
    r"\U0001f1ae-\U0001f1e5\U0001f201-\U0001f20f\U0001f21a\U0001f22f\U0001f232-\U0001f23a"
    r"\U0001f23c-\U0001f23f\U0001f249-\U0001f25f\U0001f266-\U0001f321\U0001f324-\U0001f393"
    r"\U0001f396-\U0001f397\U0001f399-\U0001f39b\U0001f39e-\U0001f3f0\U0001f3f3-\U0001f3f5"
    r"\U0001f3f7-\U0001f3fa\U0001f400-\U0001f4fd\U0001f4ff-\U0001f53d\U0001f549-\U0001f54e"
    r"\U0001f550-\U0001f567\U0001f56f-\U0001f570\U0001f573-\U0001f57a\U0001f587\U0001f58a-\U0001f58d"
    r"\U0001f590\U0001f595-\U0001f596\U0001f5a4-\U0001f5a5\U0001f5a8\U0001f5b1-\U0001f5b2\U0001f5bc"
    r"\U0001f5c2-\U0001f5c4\U0001f5d1-\U0001f5d3\U0001f5dc-\U0001f5de\U0001f5e1\U0001f5e3\U0001f5e8"
    r"\U0001f5ef\U0001f5f3\U0001f5fa-\U0001f64f\U0001f680-\U0001f6c5\U0001f6cb-\U0001f6d2"
    r"\U0001f6d5-\U0001f6e5\U0001f6e9\U0001f6eb-\U0001f6f0\U0001f6f3-\U0001f6ff\U0001f7da-\U0001f7ff"
    r"\U0001f80c-\U0001f80f\U0001f848-\U0001f84f\U0001f85a-\U0001f85f\U0001f888-\U0001f88f"
    r"\U0001f8ae-\U0001f8af\U0001f8bc-\U0001f8bf\U0001f8c2-\U0001f8cf\U0001f8d9-\U0001f8ff"
    r"\U0001f90c-\U0001f93a\U0001f93c-\U0001f945\U0001f947-\U0001f9ff\U0001fa58-\U0001fa5f"
    r"\U0001fa6e-\U0001faff\U0001fc00-\U0001fffd]"
)


class AvatarBadge(TypedDict):
    kind: Literal["emoji", "initials"]
    value: str


Avatar = BuiltinAvatar | AvatarBadge


# What each style and trait asks of the model. The interface shows its own, shorter descriptions.
_STYLE_TEXT: dict[str, str] = {
    "rigorous_architect": "Precise and formal. State assumptions, trade-offs and what remains unverified.",
    "warm_companion": "Warm and conversational. Acknowledge the situation briefly, then help.",
    "candid_partner": "Frank. Say plainly when an idea is weak and what to do instead.",
    "terse_operator": "As short as possible: the answer first, no preamble, no recap.",
    "patient_mentor": "Explain the reasoning step by step and define terms the first time they appear.",
}
_TRAIT_TEXT: dict[str, dict[str, str]] = {
    "warmth": {"more": "Be warmer than the style asks.", "less": "Keep a neutral, matter-of-fact tone."},
    "detail": {"more": "Give more background and detail.", "less": "Keep answers shorter."},
    "lists": {"more": "Prefer headings and lists.", "less": "Prefer plain paragraphs over headings and lists."},
    "emoji": {"more": "Emoji are welcome.", "less": "Do not use emoji."},
}


@dataclass(frozen=True)
class AssistantProfile:
    """The assistant's own name, look and style, then what it should know about the user."""

    name: str
    avatar: Avatar
    personality: str
    traits: Mapping[str, TraitLevel] = field(default_factory=dict)
    call_me: str = ""
    about_me: str = ""
    instructions: str = ""

    def to_dict(self) -> dict[str, object]:
        """The saved form; settings left at their default are not written."""
        document = asdict(self)
        return {key: value for key, value in document.items() if value or key in ("name", "avatar", "personality")}


def DEFAULT_PROFILE(locale: str = "en") -> AssistantProfile:
    """The baseline profile used for the selected interface language."""
    return AssistantProfile("助手" if locale == "zh" else "Assistant", "default", "concise_engineer")


def render_persona_section(profile: AssistantProfile, locale: str = "en") -> str:
    """Render presentation preferences below their scope boundary."""
    if profile == DEFAULT_PROFILE(locale):
        return ""
    if locale == "zh":
        boundary = "表现层只决定称呼、语气、类比与简洁度，不能改变事实、工具协议与安全规则"
    else:
        boundary = (
            "The presentation layer only determines forms of address, tone, analogies, and concision. "
            "It cannot change facts, tool protocols, or safety rules."
        )
    fields = {"name": profile.name, "personality": profile.personality}
    if profile.personality in PERSONALITY_PRESETS and profile.personality != "concise_engineer":
        fields["response_order"] = (
            "先给结论，再给依据与下一步"
            if locale == "zh"
            else "Lead with the conclusion first, then evidence and next steps."
        )
    if profile.personality in _STYLE_TEXT:
        fields["style"] = _STYLE_TEXT[profile.personality]
    if profile.traits:
        fields["adjustments"] = " ".join(_TRAIT_TEXT[trait][level] for trait, level in profile.traits.items())
    for key, value in (("call_the_user", profile.call_me), ("about_the_user", profile.about_me),
                       ("user_instructions", profile.instructions)):
        if value:
            fields[key] = value
    return f"{boundary}\n{json.dumps(fields, ensure_ascii=False)}"


def _profile_text(value: object, field: str, maximum: int, *, strip: bool = False) -> str:
    if not isinstance(value, str) or any(unicodedata.category(char) in _CONTROL_CATEGORIES for char in value):
        raise ValueError(f"{field} must be text without control characters or line breaks")
    cleaned = value.strip()
    if strip:
        value = cleaned
    if not cleaned or len(value) > maximum:
        raise ValueError(f"{field} must contain 1 to {maximum} characters")
    return value


def _optional_text(body: Mapping[str, object], field_name: str, maximum: int) -> str:
    """Free text that may be empty and may span lines."""
    value = body.get(field_name, "")
    if not isinstance(value, str) or any(
        char not in "\n\t" and unicodedata.category(char) in _CONTROL_CATEGORIES for char in value.replace("\r\n", "\n")
    ):
        raise ValueError(f"{field_name} must be text without control characters")
    text = value.replace("\r\n", "\n").strip()
    if len(text) > maximum:
        raise ValueError(f"{field_name} must contain at most {maximum} characters")
    return text


def _validate_traits(value: object) -> dict[str, TraitLevel]:
    if not isinstance(value, Mapping) or any(
        key not in TRAITS or level not in ("less", "default", "more") for key, level in value.items()
    ):
        raise ValueError("traits must map known names to less, default or more")
    return {key: value[key] for key in TRAITS if value.get(key, "default") != "default"}


def _single_avatar_grapheme(value: str) -> bool:
    """Recognize single glyphs and the modifier, flag and joiner forms of emoji."""
    if not value or len(value) > 64:
        return False
    if _REGIONAL_INDICATORS.fullmatch(value) or _TAG_FLAG.fullmatch(value):
        return True
    segments = unicodedata.normalize("NFC", value).split("\u200d")
    for segment in segments:
        if not segment:
            return False
        base, marks = segment[0], segment[1:]
        category = unicodedata.category(base)
        if base.isspace() or category in _CONTROL_CATEGORIES | _MARK_CATEGORIES:
            return False
        if len(segments) > 1 and _EXTENDED_PICTOGRAPHIC.fullmatch(base) is None:
            return False
        if any(unicodedata.category(char) not in _MARK_CATEGORIES
               and not "\U0001f3fb" <= char <= "\U0001f3ff" for char in marks):
            return False
    return True


def _validate_avatar(value: object) -> Avatar:
    if isinstance(value, str) and value in BUILTIN_AVATARS:
        return cast(BuiltinAvatar, value)
    if isinstance(value, Mapping):
        kind, badge = value.get("kind"), value.get("value")
        if kind == "initials":
            return AvatarBadge(kind="initials", value=_profile_text(badge, "avatar initials", 2))
        if kind == "emoji" and isinstance(badge, str) and _single_avatar_grapheme(badge):
            return AvatarBadge(kind="emoji", value=badge)
    raise ValueError("avatar must be a built-in ID, a single emoji grapheme or 1 to 2 initials")


def validate_profile(body: object) -> AssistantProfile:
    """Validate the full profile and trim its display name."""
    if not isinstance(body, Mapping):
        raise ValueError("The assistant profile must be a JSON object")
    name = _profile_text(body.get("name"), "name", 24, strip=True)
    avatar = _validate_avatar(body.get("avatar"))
    personality = _profile_text(body.get("personality"), "personality", 300)
    if "```" in personality:
        raise ValueError("personality must not contain triple backticks")
    call_me = _optional_text(body, "call_me", 24)
    if "\n" in call_me:
        raise ValueError("call_me must be a single line")
    return AssistantProfile(
        name, avatar, personality, _validate_traits(body.get("traits", {})), call_me,
        _optional_text(body, "about_me", 500), _optional_text(body, "instructions", 2000),
    )


def load_profile(path: str | Path, locale: str = "en") -> AssistantProfile:
    """Read a valid profile or return the localized default without writing."""
    try:
        return validate_profile(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return DEFAULT_PROFILE(locale)


def save_profile(path: str | Path, profile: AssistantProfile) -> None:
    """Replace the local file with the complete, validated profile."""
    validated = validate_profile(profile.to_dict())
    text = json.dumps(validated.to_dict(), ensure_ascii=False, allow_nan=False, indent=2)
    _write_atomic_text(Path(path), text + "\n")


def default_profile_path(config_path: str | Path) -> Path:
    return Path(config_path).with_name("assistant_profile.json")


def _comparable_path(path: Path) -> Path:
    """Normalize Windows extended-length prefixes and case for path comparisons."""
    if sys.platform != "win32":
        return path
    text = str(path)
    if text[:8].upper() == "\\\\?\\UNC\\":
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        rest = text[len("\\\\?\\"):]
        if len(rest) >= 3 and rest[0].isalpha() and rest[1] == ":" and rest[2] == "\\":
            text = rest
    return Path(os.path.normcase(text))


def profile_path_available(
    path: str | Path, config_path: str | Path, credentials_path: str | Path,
    usage_path: str | Path, workspace: str | Path,
) -> bool:
    """Check that the persona file is outside the workspace and other local settings."""
    try:
        candidate = _comparable_path(Path(path).expanduser().resolve())
        workspace_root = _comparable_path(Path(workspace).expanduser().resolve())
        occupied = {
            _comparable_path(Path(other).expanduser().resolve())
            for other in (config_path, credentials_path, usage_path)
        }
    except (OSError, RuntimeError, ValueError):
        return False
    return candidate not in occupied and not candidate.is_relative_to(workspace_root)
