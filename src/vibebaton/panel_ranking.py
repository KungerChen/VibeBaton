"""Arena leaderboard ranks used to pick panel specialists: fetched once a day, cached, always optional.

Source: the Arena leaderboard dataset (``lmarena-ai/leaderboard-dataset`` on Hugging Face, CC BY 4.0),
read through the public datasets-server API. Requests carry nothing about the user or the project.
Every caller must work without a ranking: no cache, a failed fetch or a model that is not listed all
fall back to the catalog order.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Mapping

from ._atomic_fs import atomic_replace, suppress_unlink
from .model_catalog import (
    DAILY_SYNC_INTERVAL_SEC,
    DEFAULT_SYNC_TIMEOUT_SEC,
    FUTURE_TIMESTAMP_TOLERANCE_SEC,
    HOURLY_CHECK_INTERVAL_SEC,
    CatalogFetcher,
    ModelCatalogEntry,
    _default_fetcher,
    resolve_catalog_cache_path,
)

RANKING_SOURCE = "Arena"
RANKING_DATASET = "lmarena-ai/leaderboard-dataset"
_FILTER_URL = "https://datasets-server.huggingface.co/filter"
_PAGE = 100
_MAX_PAGES = 20
# The API answers 503 now and then and works a few seconds later.
_ATTEMPTS = 3
_RETRY_PAUSE_SEC = 4.0
# The board each shipped panel perspective is ranked by: (dataset config, category). This mapping is
# VibeBaton's own choice; Arena publishes no board for these review angles.
PERSPECTIVE_BOARDS: dict[str, tuple[str, str]] = {
    "UX & Copy": ("text", "creative_writing"),
    "Visual & Structure": ("webdev", "overall"),
    # Whether claims hold up. No Arena board measures security review, so "Safety" has no rank of its own.
    "Source & Safety": ("text_factuality", "overall"),
}
# The board the backend scenario's models are ranked by. Kept apart from the panel's perspectives.
EXTRA_BOARDS: dict[str, tuple[str, str]] = {"Agentic Code": ("agent_task_outcome", "code")}
_LOCK = threading.Lock()


def resolve_ranking_cache_path(catalog_cache_path: str | Path | None = None) -> Path:
    """The ranking cache sits next to the model catalog cache."""
    return resolve_catalog_cache_path(catalog_cache_path).with_name("panel_ranking_cache.json")


def resolve_scene_ranking_cache_path(catalog_cache_path: str | Path | None = None) -> Path:
    """The scene ranking cache sits next to the panel ranking cache."""
    return resolve_catalog_cache_path(catalog_cache_path).with_name("scene_ranking_cache.json")


def normalize_model_name(name: str) -> str:
    """One key for a board name and a catalog label or ID: no effort note, release date or punctuation."""
    text = re.sub(r"\([^)]*\)", "", name).strip().lower()
    text = re.sub(r"[-_ ]20\d{6}(?=$|[-_ ])", "", text)
    return re.sub(r"[^a-z0-9]+", "", text)


def model_rank(ranking: Mapping[str, Any] | None, perspective: str, entry: ModelCatalogEntry) -> int | None:
    """The model's rank on the perspective's board; None when there is no ranking or it is not listed."""
    if not isinstance(ranking, Mapping):
        return None
    boards = ranking.get("boards")
    if not isinstance(boards, Mapping):
        return None
    board = boards.get(perspective)
    if not isinstance(board, Mapping):
        return None
    ranks = board.get("ranks")
    if not isinstance(ranks, Mapping):
        return None
    rank = ranks.get(normalize_model_name(entry["label"]), ranks.get(normalize_model_name(entry["id"])))
    return rank if isinstance(rank, int) and not isinstance(rank, bool) else None


def _fetch_page(url: str, fetcher: CatalogFetcher, timeout_sec: float, pause: Callable[[float], Any]) -> Any:
    for attempt in range(_ATTEMPTS):
        try:
            return fetcher(url, timeout_sec)
        except OSError:
            if attempt == _ATTEMPTS - 1:
                raise
            pause(_RETRY_PAUSE_SEC)


def _fetch_board(config: str, category: str, fetcher: CatalogFetcher, timeout_sec: float,
                 pause: Callable[[float], Any] = time.sleep) -> dict[str, Any]:
    ranks: dict[str, int] = {}
    as_of = ""
    offset = 0
    for _ in range(_MAX_PAGES):
        query = urllib.parse.urlencode({
            "dataset": RANKING_DATASET, "config": config, "split": "latest",
            "where": f"\"category\"='{category}'", "offset": offset, "length": _PAGE,
        })
        raw = _fetch_page(f"{_FILTER_URL}?{query}", fetcher, timeout_sec, pause)
        payload = raw if isinstance(raw, Mapping) else json.loads(raw)
        rows = payload["rows"]
        for item in rows:
            row = item["row"]
            key, rank = normalize_model_name(str(row["model_name"])), int(row["rank"])
            # A model listed at several efforts keeps its best row.
            if key and (key not in ranks or rank < ranks[key]):
                ranks[key] = rank
            as_of = max(as_of, str(row.get("leaderboard_publish_date") or "")[:10])
        # The server may return fewer rows than asked for; move on by what actually came back.
        offset += len(rows)
        if not rows or offset >= int(payload["num_rows_total"]):
            break
    if not ranks:
        raise ValueError(f"Arena board {config}/{category} is empty")
    return {"as_of": as_of, "ranks": ranks}


def _read_cache(path: Path) -> dict[str, Any]:
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return cache if isinstance(cache, dict) else {}


def _write_cache(path: Path, cache: dict[str, Any]) -> None:
    """Replace the cache atomically; a symlinked target is refused."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError(f"Refusing to write the panel ranking cache through a symlink: {path}")
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(cache, ensure_ascii=False))
        if path.is_symlink():
            raise OSError(f"Refusing to write the panel ranking cache through a symlink: {path}")
        atomic_replace(tmp_name, path)
    except BaseException:
        suppress_unlink(tmp_name)
        raise


def read_panel_ranking(cache_path: str | Path) -> dict[str, Any] | None:
    """``{"as_of", "boards": {perspective: {"as_of", "ranks"}}}`` from the cache, or None when unusable."""
    boards = _read_cache(Path(cache_path)).get("boards")
    if not isinstance(boards, dict) or not boards:
        return None
    usable = {
        name: board for name, board in boards.items()
        if isinstance(board, dict) and isinstance(board.get("ranks"), dict) and board["ranks"]
    }
    if not usable:
        return None
    return {"as_of": max(str(board.get("as_of") or "") for board in usable.values()), "boards": usable}


def read_scene_ranking(catalog_cache_path: str | Path | None = None) -> dict[str, Any] | None:
    """The panel and scene caches merged, the scene cache winning a shared board; None when neither reads."""
    panel = read_panel_ranking(resolve_ranking_cache_path(catalog_cache_path))
    scene = read_panel_ranking(resolve_scene_ranking_cache_path(catalog_cache_path))
    readings = [ranking for ranking in (panel, scene) if ranking is not None]
    if not readings:
        return None
    boards: dict[str, Any] = {}
    for ranking in readings:
        boards.update(ranking["boards"])
    return {"as_of": max(ranking["as_of"] for ranking in readings), "boards": boards}


def sync_panel_ranking(
    *,
    cache_path: str | Path,
    boards: Mapping[str, tuple[str, str]] | None = None,
    fetcher: CatalogFetcher = _default_fetcher,
    now_fn: Callable[[], float] = time.time,
    timeout_sec: float = DEFAULT_SYNC_TIMEOUT_SEC,
    pause: Callable[[float], Any] = time.sleep,
) -> dict[str, Any]:
    """Fetch the boards when the cache is a day old.

    A board that cannot be fetched keeps its previous ranks and the reason is recorded; the cache is
    stamped as fetched only when every board came through, so the hourly check tries the rest again.
    """
    path = Path(cache_path)
    with _LOCK:
        cache = _read_cache(path)
        fetched_at = cache.get("fetched_at")
        now = now_fn()
        future = isinstance(fetched_at, (int, float)) and fetched_at > now + FUTURE_TIMESTAMP_TOLERANCE_SEC
        if (isinstance(fetched_at, (int, float)) and not future
                and now - fetched_at < DAILY_SYNC_INTERVAL_SEC):
            return cache
        boards = PERSPECTIVE_BOARDS if boards is None else boards
        previous = cache.get("boards") if isinstance(cache.get("boards"), dict) else {}
        current = {name: board for name, board in previous.items() if name in boards}
        errors: list[str] = []
        for perspective, (config, category) in boards.items():
            try:
                current[perspective] = _fetch_board(config, category, fetcher, timeout_sec, pause)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                errors.append(f"{config}/{category}: {type(exc).__name__}: {exc}"[:200])
        cache = {"fetched_at": fetched_at if errors else now, "boards": current,
                 "last_error": "; ".join(errors)[:600] or None}
        try:
            _write_cache(path, cache)
        except OSError:
            pass
        return cache


def start_daily_sync(
    *, cache_path: str | Path, stop_event: threading.Event, fetcher: CatalogFetcher | None = None,
) -> threading.Thread | None:
    """Check right away and then hourly in a daemon thread (off with ``VIBEBATON_DISABLE_MODEL_SYNC=1``)."""
    if os.environ.get("VIBEBATON_DISABLE_MODEL_SYNC") == "1":
        return None

    def loop() -> None:
        while not stop_event.is_set():
            sync_panel_ranking(cache_path=cache_path, **({"fetcher": fetcher} if fetcher else {}))
            sync_panel_ranking(cache_path=Path(cache_path).with_name("scene_ranking_cache.json"),
                               boards=EXTRA_BOARDS, **({"fetcher": fetcher} if fetcher else {}))
            if stop_event.wait(HOURLY_CHECK_INTERVAL_SEC):
                return

    thread = threading.Thread(target=loop, name="vibebaton-panel-ranking-sync", daemon=True)
    thread.start()
    return thread
