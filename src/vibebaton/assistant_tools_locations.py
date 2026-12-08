"""Read-only Studio location directory for the Studio assistant."""

from __future__ import annotations

from collections.abc import Mapping

from .assistant_tools import REGISTRY, ToolContext, ToolDef, ToolResult, reject
from .studio_locations import LocationParam, assistant_locations, example_route


def _param_description(spec: LocationParam) -> str:
    """Describe one location parameter and the values it accepts."""
    kind = spec["type"]
    if kind == "enum":
        return "one of: " + ", ".join(spec["values"])
    if kind == "run_task":
        return "task ID of the run"
    if kind == "run_milestone":
        return "milestone ID of the run"
    if kind == "term":
        return "glossary term ID"
    return f"integer {spec['min']}-{spec['max']}"


def _list_locations(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """List every Studio location the assistant may open."""
    if arguments:
        return reject("list_locations", "This tool takes no arguments.")
    label_key = "label_zh" if context.view.get("locale") == "zh" else "label_en"
    return ToolResult(ok=True, data={"locations": [
        {
            "id": entry["id"],
            "kind": entry["kind"],
            "label": entry[label_key] or entry["label_en"],
            "example_route": example_route(entry["id"]),
            "params": {name: _param_description(spec) for name, spec in entry["params"].items()},
        }
        for entry in assistant_locations()
    ]})


LIST_LOCATIONS_TOOL = ToolDef(
    name="list_locations",
    description=(
        "List every Studio location the assistant may open, with its id, kind, name in the "
        "current interface language, an example route with placeholders for runtime ids, and "
        "descriptions of its parameters. Use these entries with open_view."
    ),
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
    handler=_list_locations,
)
REGISTRY[LIST_LOCATIONS_TOOL.name] = LIST_LOCATIONS_TOOL
