"""Studio destinations validated through the shared location registry."""

from __future__ import annotations

from .studio_locations import format_route, location, parse_route


def _canonical_route(
    page: str, params: dict[str, str], subs: list[tuple[str, dict[str, str]]], workspace: str | None,
) -> str:
    """Rebuild an address from parsed parts, keeping registry order and encoding."""
    page_values = dict(params)
    if workspace is not None:
        page_values["workspace"] = workspace
    canonical = format_route(page, page_values)
    for sub_id, sub_values in subs:
        values = {**params, **sub_values}
        route = location(sub_id)["route"]
        if route is not None and route["path"] is None:
            values["page"] = page
        _, separator, query = format_route(sub_id, values).partition("?")
        if separator:
            canonical += ("&" if "?" in canonical else "?") + query
    return canonical


def validate_route(route: object) -> tuple[str, str, str]:
    """Return a canonical hash and its Chinese and English labels.

    Unknown destinations raise ValueError, including settings typos that the
    frontend would otherwise redirect to Preferences.
    """
    if not isinstance(route, str) or not route or any(c in route for c in "\r\n\t\0"):
        raise ValueError("Invalid Studio route.")
    try:
        page, params, subs, workspace = parse_route(route)
        target = subs[-1][0] if subs else page
        entry = location(target)
        return _canonical_route(page, params, subs, workspace), entry["label_zh"], entry["label_en"]
    except ValueError:
        raise ValueError("Invalid Studio route.") from None
