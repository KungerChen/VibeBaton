"""Translate a run's task and criterion text into the reader's language, cached per run.

The Sign-Off view reads text written in whatever language the planner used. The frontend
translates the phrases it knows; everything else comes here once and is kept in the run's
directory, so later views of the same run never call a model again.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ._atomic_fs import atomic_replace, suppress_unlink
from .schemas import SchemaValidationError, extract_json_object

MAX_TEXTS = 400
MAX_TEXT_CHARS = 2000
BATCH_SIZE = 40
CACHE_FILE = "translations.json"
PLAIN_CACHE_FILE = "plain.json"
MODES = ("translate", "plain")

_LANGUAGES = {"zh": "Simplified Chinese", "en": "English"}
_TARGET_SCRIPT = {"zh": re.compile(r"[\u3400-\u9fff]"), "en": re.compile(r"[A-Za-z]")}
class _LockBox:
    __slots__ = ("lock", "__weakref__")

    def __init__(self) -> None:
        self.lock = threading.Lock()

    def __enter__(self) -> _LockBox:
        self.lock.acquire()
        return self

    def __exit__(self, *args: object) -> None:
        self.lock.release()


_locks: weakref.WeakValueDictionary[Path, _LockBox] = weakref.WeakValueDictionary()
_locks_guard = threading.Lock()

Dispatch = Callable[[str], "tuple[str, str] | tuple[str, str, str] | None"]


def _lock_for(path: Path) -> _LockBox:
    key = path.resolve()
    with _locks_guard:
        box = _locks.get(key)
        if box is None:
            box = _LockBox()
            _locks[key] = box
        return box


def _read_cache(path: Path) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {locale: {k: v for k, v in table.items() if isinstance(k, str) and isinstance(v, str)}
            for locale, table in data.items() if isinstance(table, dict)}


def _write_cache(path: Path, cache: dict[str, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".translations-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(cache, handle, ensure_ascii=False, indent=1, sort_keys=True)
        atomic_replace(tmp, path)
    except BaseException:
        suppress_unlink(tmp)
        raise


def _prompt(texts: list[str], locale: str, mode: str = "translate") -> str:
    items = [{"id": index, "text": text} for index, text in enumerate(texts, 1)]
    if mode == "plain":
        return (
            f"Explain each acceptance criterion of a software project in {_LANGUAGES[locale]} for a reader "
            "who does not write code.\n"
            "Say in one or two short sentences what will be checked and what the person will notice when it "
            "holds. Do not repeat or lightly reword the original: describe commands, API paths, file names, "
            "flags and code identifiers by what they do instead of naming them, and leave out test counts "
            "and file lists unless they matter to the reader. If an item is already plain everyday language, "
            "return an empty string for it.\n"
            'Return only JSON of the form {"translations":[{"id":1,"text":"..."}]} with one entry per item.\n\n'
            f"Items:\n{json.dumps(items, ensure_ascii=False)}\n"
        )
    return (
        f"Translate each item into {_LANGUAGES[locale]}. These are task titles, delivery notes and acceptance "
        "criteria from a software project.\n"
        "Keep file paths, commands, code identifiers, version numbers and product names exactly as written. "
        "Translate literally and keep the length similar; do not add explanations, quotes or extra punctuation.\n"
        'Return only JSON of the form {"translations":[{"id":1,"text":"..."}]} with one entry per item.\n\n'
        f"Items:\n{json.dumps(items, ensure_ascii=False)}\n"
    )


def _parse(text: str, batch: list[str], locale: str, mode: str = "translate") -> dict[str, str]:
    try:
        rows = extract_json_object(text).get("translations")
    except SchemaValidationError as exc:
        raise ValueError("The provider did not return a valid JSON translation object.") from exc
    if not isinstance(rows, list):
        raise ValueError("The provider response must include a translations list.")
    result: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        index, value = row.get("id"), row.get("text")
        if type(index) is not int or not 1 <= index <= len(batch) or not isinstance(value, str):
            continue
        value = value.strip()
        if mode == "plain" and (not value or value == batch[index - 1]):
            # "Nothing to explain" is an answer too: cache it so the item is not asked again.
            result[batch[index - 1]] = ""
            continue
        # A reply that is still in the source language is not a translation.
        if value and _TARGET_SCRIPT[locale].search(value):
            result[batch[index - 1]] = value
    return result


def translate_texts(texts: list[str], locale: str, *, cache_path: Path, dispatch: Dispatch | None,
                    mode: str = "translate") -> dict[str, Any]:
    """Return ``{status, translations, model, error}`` for the texts, using and filling the cache.

    ``mode="plain"`` asks for a plain-language explanation instead of a translation; an empty
    string means the text needs none.

    ``status`` is ``complete`` when every text has a translation, ``partial`` when some are
    missing, ``unavailable`` when no model could be asked, and ``failed`` when the model call
    raised before anything new was translated.
    """
    if locale not in _LANGUAGES:
        raise ValueError("locale must be zh or en")
    if mode not in MODES:
        raise ValueError("mode must be translate or plain")
    wanted = list(dict.fromkeys(text.strip() for text in texts if isinstance(text, str) and text.strip()))
    wanted = [text for text in wanted if len(text) <= MAX_TEXT_CHARS][:MAX_TEXTS]
    result: dict[str, Any] = {"status": "complete", "translations": {}, "model": None, "error": None}

    with _lock_for(cache_path):
        cache = _read_cache(cache_path)
        table = cache.setdefault(locale, {})
        missing = [text for text in wanted if text not in table]
        if missing:
            if dispatch is None:
                result["status"] = "unavailable"
            else:
                try:
                    for start in range(0, len(missing), BATCH_SIZE):
                        batch = missing[start:start + BATCH_SIZE]
                        response = dispatch(_prompt(batch, locale, mode))
                        if response is None:
                            result["status"] = "unavailable"
                            break
                        if len(response) == 3:
                            provider, model, text = response
                            result["model"] = f"{provider}:{model}"
                        else:
                            text = response[1]
                        table.update(_parse(text, batch, locale, mode))
                except Exception as exc:  # noqa: BLE001 - the view falls back to the original text
                    from .brainstorm import _safe_error

                    result["status"] = "partial" if any(text in table for text in missing) else "failed"
                    result["error"] = _safe_error(exc)
                if any(text in table for text in missing):
                    try:
                        _write_cache(cache_path, cache)
                    except OSError:
                        pass
        result["translations"] = {text: table[text] for text in wanted if text in table}
    if result["status"] == "complete" and len(result["translations"]) < len(wanted):
        result["status"] = "partial"
    return result
