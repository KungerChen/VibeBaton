"""Deterministic RFC readiness scoring and structured RFC synthesis."""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import TypedDict

from .regression_lock import FULL_COMMAND, STUDIO_MILESTONE

PLACEHOLDER_PREFIXES = ("【这里填", "[Fill in:")

# A revision joins the spec and the note with the first line. Studio's replan puts the whole rewritten blueprint
# after the second one, inside the note.
REQUESTED_CHANGES = "\n\n# Requested changes\n\n"
REVISED_BLUEPRINT = "Revised blueprint:\n\n"

_SECTION_ORDER = ("goal", "constraints", "acceptance")
_SECTION_WEIGHTS = {"goal": 30, "constraints": 25, "acceptance": 25}
_COMMAND_WEIGHT = 20
_UNFILLED_SLOT_WARNING = "Unfilled placeholder slots found outside fenced code blocks."
_MISSING_VERIFICATION_COMMAND_WARNING = (
    "Put full verification commands in a fenced code block in the acceptance section."
)
MISSING_BOUNDARIES_WARNING = (
    "The RFC involves concurrency. Add a \"Concurrency & Boundaries\" subsection under Constraints listing "
    "the interleavings that must be guaranteed and those that only need to be detected and reported."
)
_BOUNDARY_HEADING = re.compile(
    r"concurrency|boundar|known limitation|guarantee|review scope|并发|边界|已知限制|必须保证|评审口径", re.IGNORECASE,
)
_CONCURRENCY_WORDS = re.compile(
    r"\b(?:concurren\w*|threads?|threading|race conditions?|interleav\w*|locks?|locking|mutex)\b"
    r"|并发|线程|竞态|加锁|交错",
    re.IGNORECASE,
)
_BOUNDARIES_MAX_CHARS = 6000

_SECTION_PATTERNS = {
    "goal": re.compile(r"^(?:(?:goals?|objectives?)\b|目标)", re.IGNORECASE),
    "constraints": re.compile(
        r"^(?:(?:(?:hard )?constraints?|non[\s-]?goals?|out[\s-]?of[\s-]?scope)\b|约束)",
        re.IGNORECASE,
    ),
    "acceptance": re.compile(r"^(?:(?:acceptance|verification|tests?|testing)\b|验收)", re.IGNORECASE),
}

_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]*(?P<label>\S.*?)[ \t]*$")
_BOLD_RE = re.compile(
    r"^[ \t]{0,3}(?:[-*+][ \t]+)?(?:\*\*|__)(?P<label>[^*_\n]+?)(?:\*\*|__)(?P<rest>.*)$",
)
_FENCE_RE = re.compile(r"^(?P<fence>`{3,}|~{3,})(?P<rest>.*)$")

_AMBIGUITY_PATTERNS = {
    "TBD": re.compile(r"\bTBD\b", re.IGNORECASE),
    "TODO": re.compile(r"\bTODO\b", re.IGNORECASE),
    "etc.": re.compile(r"\betc\.", re.IGNORECASE),
    "maybe": re.compile(r"\bmaybe\b", re.IGNORECASE),
}

_NPM_OPTION = (
    r"--?[A-Za-z][\w-]*(?:[ \t]*=[ \t]*[^\s-][^\s]*|[ \t]+[^\s-][^\s]*)?"
)
_NPM_LEAD = rf"\bnpm(?:[ \t]+{_NPM_OPTION})*[ \t]+"

_COMMAND_PATTERNS = (
    ("python -m unittest", re.compile(r"\bpython(?:3(?:\.\d+)?)?\s+-m\s+unittest\b", re.IGNORECASE)),
    ("npm test", re.compile(_NPM_LEAD + r"(?:(?:run[ \t]+)?test|t)\b", re.IGNORECASE)),
    ("npm run", re.compile(_NPM_LEAD + r"run\b", re.IGNORECASE)),
    ("cargo test", re.compile(r"\bcargo\s+test\b", re.IGNORECASE)),
    ("go test", re.compile(r"\bgo\s+test\b", re.IGNORECASE)),
    ("make test", re.compile(r"\bmake\s+test\b", re.IGNORECASE)),
    ("dotnet test", re.compile(r"\bdotnet\s+test\b", re.IGNORECASE)),
    ("pytest", re.compile(r"\bpytest\b", re.IGNORECASE)),
    ("unittest", re.compile(r"\bunittest\b", re.IGNORECASE)),
    ("vitest", re.compile(r"\bvitest\b", re.IGNORECASE)),
    ("npx", re.compile(r"\bnpx\b", re.IGNORECASE)),
    ("mvn", re.compile(r"\bmvnw?\b", re.IGNORECASE)),
    ("gradle", re.compile(r"\bgradlew?\b", re.IGNORECASE)),
)

_NUMBERED_ITEM = re.compile(r"^[ \t]*\d+[.)][ \t]*\S")

_SHELL_LANGUAGES = frozenset({
    "bash", "bat", "batch", "cmd", "console", "fish", "powershell", "ps1", "pwsh",
    "sh", "shell", "zsh",
})
_DATA_LANGUAGES = frozenset({"json", "json5", "jsonc", "jsonl", "ndjson"})
_PLAIN_LANGUAGES = frozenset({"", "output", "plaintext", "text", "txt"})

_COMMENT_LINE = re.compile(r"^(?:#|::|rem(?:\s|$))", re.IGNORECASE)
# A shell prompt (the block is a terminal transcript) or a step that only changes the directory or
# environment for the lines after it: such a block's lines cannot run one by one as written.
_SCRIPT_STEP = re.compile(
    r"^(?:\$\s|\$[\w:]+\s*=|(?:cd|pushd|popd|export|set|setlocal|source|unset|\.)(?:\s[^&|;]*)?$|[A-Za-z_]\w*=\S*$)",
    re.IGNORECASE,
)


class RFCReadiness(TypedDict):
    score: int
    safe_for_overnight: bool
    missing_sections: list[str]
    warnings: list[str]
    detected_commands: list[str]


class GeneratedRFC(TypedDict):
    rfc_markdown: str
    readiness: RFCReadiness


def _clean_label(label: str) -> str:
    label = label.strip().strip("*_`").strip().rstrip("#").strip()
    label = re.sub(r"^(?:\d+[.)]\s+|(?:\d+|[一二三四五六七八九十百零]+)[、．]\s*|[一二三四五六七八九十百零]+\.\s*)", "", label)
    label = re.sub(r"\s+", " ", label)
    return label.rstrip(":：").strip()


def _match_section(label: str) -> str | None:
    for section in _SECTION_ORDER:
        if _SECTION_PATTERNS[section].match(label):
            return section
    return None


def _fence_parts(line: str) -> tuple[str, int, str] | None:
    match = _FENCE_RE.match(line.lstrip(" \t"))
    if match is None:
        return None
    fence = match.group("fence")
    return fence[0], len(fence), match.group("rest")


def _opening_fence(line: str) -> tuple[str, int, str] | None:
    parts = _fence_parts(line)
    if parts is None:
        return None
    marker, length, rest = parts
    if marker == "`" and "`" in rest:
        return None
    info = rest.strip()
    language = info.split()[0].strip("{}").lstrip(".").lower() if info else ""
    return marker, length, language


def _closes_fence(line: str, opener: tuple[str, int, str]) -> bool:
    parts = _fence_parts(line)
    if parts is None:
        return False
    marker, length, rest = parts
    return marker == opener[0] and length >= opener[1] and not rest.strip()


def _label_tail(label: str, section: str) -> str:
    match = _SECTION_PATTERNS[section].match(label)
    if match is None:
        return ""
    tail = label[match.end():].lstrip()
    if not tail or tail[0] not in ":：-—–":
        return ""
    return tail.strip(" \t:：-—–")


def _parse_heading(line: str) -> tuple[str, str | None, str] | None:
    heading = _HEADING_RE.match(line)
    if heading is not None:
        label = _clean_label(heading.group("label"))
        section = _match_section(label)
        return label, section, _label_tail(label, section) if section else ""

    bold = _BOLD_RE.match(line)
    if bold is None:
        return None
    label = _clean_label(bold.group("label"))
    section = _match_section(label)
    if section is None:
        if not _BOUNDARY_HEADING.search(label):
            return None
        return label, None, ""
    rest = bold.group("rest").strip(" \t:：-—–")
    inline_body = " ".join(part for part in (_label_tail(label, section), rest) if part)
    return label, section, inline_body


def _logical_commands(lines: list[str]) -> list[str]:
    commands: list[str] = []
    pending = ""
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        pending = f"{pending} {stripped}" if pending else stripped
        if pending.endswith("\\"):
            pending = pending[:-1].rstrip()
            continue
        commands.append(pending)
        pending = ""
    if pending:
        commands.append(pending)
    return commands


def _looks_like_json(lines: list[str]) -> bool:
    text = "\n".join(lines).strip()
    if not text or text[0] not in "[{":
        return False
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def _is_data_block(language: str, lines: list[str]) -> bool:
    if language in _DATA_LANGUAGES or language.startswith("json"):
        return True
    if language in _SHELL_LANGUAGES:
        return False
    return language in _PLAIN_LANGUAGES and _looks_like_json(lines)


def _detect_commands(text: str) -> list[str]:
    # Keep module names intact in multi-command acceptance blocks.
    line = text.strip()
    if line in (FULL_COMMAND, STUDIO_MILESTONE) or line.startswith(FULL_COMMAND + " "):
        return [line]
    matches: list[tuple[int, int, str]] = []
    for name, pattern in _COMMAND_PATTERNS:
        for match in pattern.finditer(text):
            matches.append((match.start(), match.end(), name))
    matches.sort(key=lambda match: (match[0], -(match[1] - match[0])))

    detected: list[str] = []
    covered_until = -1
    for start, end, name in matches:
        if start < covered_until:
            continue
        if name not in detected:
            detected.append(name)
        covered_until = end
    return detected


def _contains_placeholder(text: str) -> bool:
    return any(prefix in text for prefix in PLACEHOLDER_PREFIXES)


def _command_lines_in_block(language: str, block: list[str]) -> list[str]:
    if _is_data_block(language, block):
        return []
    if language in _SHELL_LANGUAGES:
        lines = _logical_commands(block)
    else:
        lines = [line.strip() for line in block if line.strip()]
    # The later commands still need a setup step that contains a template slot.
    if any(_SCRIPT_STEP.match(line) for line in lines):
        return []
    return [line for line in lines if not _contains_placeholder(line)]


def _commands_in_block(language: str, block: list[str], *, allow_custom: bool) -> list[str]:
    lines = [
        line for line in _command_lines_in_block(language, block) if not _COMMENT_LINE.match(line)
    ]
    commands: list[str] = []
    for line in lines:
        names = _detect_commands(line)
        if not names and allow_custom and (language in _SHELL_LANGUAGES or len(lines) == 1):
            names = [line]
        commands.extend(names)
    return commands


def _atx_heading_level(line: str) -> int:
    stripped = line.lstrip(" \t")
    return len(stripped) - len(stripped.lstrip("#"))


def _parse_document(
    text: str, *, include_bold_boundaries: bool = False,
) -> tuple[dict[str, list[str]], list[str], list[str], list[tuple[str, list[str]]], set[str]]:
    sections: dict[str, list[str]] = {}
    headings: list[str] = []
    commands: list[str] = []
    acceptance_blocks: list[tuple[str, list[str]]] = []
    populated: set[str] = set()
    section: str | None = None
    section_level: int | None = None
    fence: tuple[str, int, str] | None = None
    block: list[str] = []

    for line in text.splitlines():
        if fence is not None:
            if _closes_fence(line, fence):
                commands.extend(_commands_in_block(
                    fence[2], block, allow_custom=section == "acceptance",
                ))
                if section == "acceptance":
                    acceptance_blocks.append((fence[2], block))
                if section is not None and any(part.strip() for part in block):
                    populated.add(section)
                fence = None
            else:
                block.append(line)
            continue

        fence = _opening_fence(line)
        if fence is not None:
            block = []
            continue

        commands.extend(_detect_commands(line))
        heading = _parse_heading(line)
        if heading and heading[1] is None and not include_bold_boundaries and _BOLD_RE.match(line):
            heading = None  # A bold note must not remove commands from an existing plan.
        if heading is not None:
            label, next_section, inline_body = heading
            headings.append(label)
            level = _atx_heading_level(line) if _HEADING_RE.match(line) else None
            if next_section is not None:
                if not (
                    next_section == section
                    and level is not None
                    and section_level is not None
                    and level > section_level
                ):
                    section_level = level
                section = next_section
                sections.setdefault(section, []).append(inline_body)
                if inline_body.strip():
                    populated.add(section)
            elif section is None or section_level is None or level is None or level <= section_level:
                section = None
                section_level = None
            else:
                sections[section].append("")
        elif section is not None:
            sections[section].append(line)
            if line.strip():
                populated.add(section)

    if fence is not None:
        commands.extend(_commands_in_block(fence[2], block, allow_custom=False))
        if section is not None and any(part.strip() for part in block):
            populated.add(section)
    return sections, headings, list(dict.fromkeys(commands)), acceptance_blocks, populated


def _strip_fenced_blocks(text: str) -> str:
    kept: list[str] = []
    fence: tuple[str, int, str] | None = None
    for line in text.splitlines():
        if fence is not None:
            if _closes_fence(line, fence):
                fence = None
            continue
        opening = _opening_fence(line)
        if opening is not None:
            fence = opening
            continue
        kept.append(line)
    return "\n".join(kept)


def extract_boundary_sections(rfc_text: str) -> str:
    """Return every concurrency, boundary or known-limitation section of the RFC, headings included."""
    chunks: list[list[str]] = []
    active_level: int | None = None
    fence: tuple[str, int, str] | None = None
    for line in rfc_text.splitlines():
        heading = None
        if fence is not None:
            if _closes_fence(line, fence):
                fence = None
        elif (opening := _opening_fence(line)) is not None:
            fence = opening
        else:
            heading = _HEADING_RE.match(line)
        if heading is not None:
            level = len(line.lstrip(" ")) - len(line.lstrip(" ").lstrip("#"))
            if active_level is not None and level <= active_level:
                active_level = None
            if active_level is None and _BOUNDARY_HEADING.search(heading.group("label")):
                active_level = level
                chunks.append([])
        if active_level is not None:
            chunks[-1].append(line)
    text = "\n\n".join("\n".join(chunk).strip() for chunk in chunks)
    return text if len(text) <= _BOUNDARIES_MAX_CHARS else text[:_BOUNDARIES_MAX_CHARS].rstrip() + "\n…"


def check_rfc_readiness(rfc_text: str) -> RFCReadiness:
    """Score the RFC and check whether its acceptance commands are ready to run."""
    sections, headings, detected_commands, acceptance_blocks, populated = _parse_document(rfc_text)
    missing_sections = [section for section in _SECTION_ORDER if section not in populated]

    warnings: list[str] = []
    scannable = _strip_fenced_blocks(rfc_text)
    for marker, pattern in _AMBIGUITY_PATTERNS.items():
        if pattern.search(scannable):
            warnings.append(f"Ambiguity marker {marker!r} found.")
    if any("?" in heading for heading in headings):
        warnings.append("Question mark found in a heading.")

    if "goal" in populated:
        goal_text = " ".join(" ".join(sections["goal"]).split())
        if len(goal_text) < 40:
            warnings.append("Goal is shorter than 40 characters.")
    if "acceptance" in populated and not any(
        _NUMBERED_ITEM.match(line) for line in sections["acceptance"]
    ):
        warnings.append("Acceptance criteria are not numbered.")

    score = sum(_SECTION_WEIGHTS[section] for section in _SECTION_ORDER if section in populated)
    if detected_commands:
        score += _COMMAND_WEIGHT
    score = max(0, score - 5 * len(warnings))

    # Add launch guidance after applying the scoring penalties.
    has_unfilled_slots = _contains_placeholder(scannable)
    has_verification_commands = bool(_verification_commands_from_blocks(acceptance_blocks))
    if has_unfilled_slots:
        warnings.append(_UNFILLED_SLOT_WARNING)
    if not has_verification_commands and (detected_commands or "acceptance" in populated):
        warnings.append(_MISSING_VERIFICATION_COMMAND_WARNING)
    if _CONCURRENCY_WORDS.search(scannable) and not extract_boundary_sections(rfc_text):
        warnings.append(MISSING_BOUNDARIES_WARNING)

    return {
        "score": score,
        "safe_for_overnight": (
            score >= 70 and not missing_sections and bool(detected_commands)
            and not has_unfilled_slots and has_verification_commands
        ),
        "missing_sections": missing_sections,
        "warnings": warnings,
        "detected_commands": detected_commands,
    }


def _verification_commands_from_blocks(acceptance_blocks: list[tuple[str, list[str]]]) -> list[str]:
    commands: list[str] = []
    for language, block in acceptance_blocks:
        if language and (language not in _SHELL_LANGUAGES or language == "console"):
            continue
        lines = _command_lines_in_block(language, block)
        if not language and len(lines) > 1:
            lines = [line for line in lines if _detect_commands(line)]
        commands.extend(line for line in lines if not _COMMENT_LINE.match(line))
    return list(dict.fromkeys(commands))


def split_note(note: str) -> tuple[str, str]:
    """What a revision asks for in words, and the revised blueprint it brings, if any."""
    note = note.replace("\r\n", "\n").replace("\r", "\n")
    words, _, blueprint = note.partition(REVISED_BLUEPRINT)
    return (words, blueprint) if blueprint.strip() else (note, "")


_LINE_NOTES = "## Line annotations"


def original_line_notes(words: str, saved: object) -> tuple[str, str] | None:
    """Restore the saved quotes only when this client sent that exact annotation block."""
    if not isinstance(saved, str):
        return None
    notes = saved.strip().replace("\r\n", "\n").replace("\r", "\n")
    if not notes.startswith(_LINE_NOTES + "\n"):
        return None
    # Studio protects the blueprint separator with a space. Older clients also escaped inline labels.
    marker = REVISED_BLUEPRINT.rstrip()
    for encoded in (notes, notes.replace(REVISED_BLUEPRINT, marker + " \n\n"), notes.replace(marker, marker + " ")):
        prefix, match, tail = words.rstrip().rpartition(encoded)
        if match and not tail and (not prefix or prefix.endswith("\n\n")):
            return prefix, notes
    return None


def _annotation_blocks(text: str, *, require_header: bool) -> list[str]:
    """Read complete notes, keeping headings inside a quoted diff or comment as ordinary text."""
    lines = text.splitlines()
    blocks = []
    enabled = not require_header
    start = None
    fence = None
    for index, line in enumerate(lines):
        if fence:
            if _closes_fence(line, fence):
                if start is not None and fence[2] == "text":
                    blocks.append("\n".join(lines[start:index + 1]))
                    start = None
                fence = None
        elif line == _LINE_NOTES:
            enabled = True
        elif enabled and re.fullmatch(r"### .+:\d+(?:-\d+)? \((?:old|new)\)", line):
            start = index  # Early clients omitted the "Note on" prefix.
        elif line.strip():
            fence = _opening_fence(line)
            if not fence or start is None:
                start = None
                enabled = not require_header
    return blocks


def line_notes(words: str, sent: list[str] | None = None) -> str:
    """Carry over each original annotation that the user kept in the chat."""
    kept = _annotation_blocks(words, require_header=True)
    if kept and sent is not None:
        available = Counter(note for turn in sent for note in _annotation_blocks(turn, require_header=False))
        selected = []
        for note in kept:
            if available[note]:
                available[note] -= 1
                selected.append(note)
        kept = selected
    return "\n\n".join([_LINE_NOTES, *kept]) if kept else ""


def with_request(spec: str, words: str) -> str:
    """The spec, and below it what was asked for in words. Quoting every line keeps it from reading as the spec's own."""
    quoted = "\n".join(f"> {line}".rstrip() for line in words.strip().splitlines())
    # A top-level heading ends whatever section the spec closes with.
    return spec.rstrip() + (REQUESTED_CHANGES + quoted if quoted else "") + "\n"


def extract_verification_commands(rfc_text: str) -> list[str]:
    """Return full command lines from closed acceptance fences in order, with duplicates removed.

    Extraction takes each logical command from a shell fence or the selected command lines
    from an unlabelled fence. It skips data blocks, console transcripts, blank lines, comments,
    and template placeholders. A shell prompt or standalone setup step makes the whole block
    ineligible because subsequent lines depend on its shell context.
    """
    return _verification_commands_from_blocks(_parse_document(rfc_text)[3])


def generate_structured_rfc(
    goal: str,
    constraints: str = "",
    acceptance_cmd: str = "",
    non_goals: str = "",
) -> GeneratedRFC:
    """Build a sectioned RFC and return its deterministic readiness report."""
    command = acceptance_cmd.strip()
    if command:
        backtick_runs = re.findall(r"`{3,}", command)
        fence = "`" * (max(map(len, backtick_runs), default=2) + 1)
        acceptance = (
            "1. The verification command exits successfully.\n\n"
            f"{fence}bash\n{command}\n{fence}"
        )
    else:
        acceptance = "TODO: add numbered acceptance criteria and a concrete verification command."
    rfc_markdown = "\n".join((
        "# RFC",
        "",
        "## Goal",
        "",
        goal.strip(),
        "",
        "## Constraints",
        "",
        constraints.strip() or "- None specified.",
        "",
        "## Non-goals",
        "",
        non_goals.strip() or "- None specified.",
        "",
        "## Acceptance Criteria",
        "",
        acceptance,
        "",
    ))
    return {"rfc_markdown": rfc_markdown, "readiness": check_rfc_readiness(rfc_markdown)}
