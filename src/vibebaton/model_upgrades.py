"""Workspace-bound model upgrade previews and selected writes."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import tomllib
from typing import Any

from . import model_catalog, studio_settings


def project_uses(roles: Mapping[str, Any]) -> list[model_catalog.UpgradeUse]:
    uses = []
    for name, role in roles.items():
        provider = role.get("provider", "")
        if "model" in role:
            uses.append(model_catalog.UpgradeUse("role", name, role["model"], provider))
        entries = role.get("fallback", [])
        if not isinstance(entries, list):
            raise ValueError(f"Expected an inline fallback array for role {name!r}")
        for index, entry in enumerate(entries):
            if isinstance(entry, str):
                spec, owner = entry, "" if ":" in entry else provider
            elif isinstance(entry, dict) and isinstance(entry.get("model"), str) and isinstance(entry.get("provider"), str):
                spec, owner = entry["model"], entry["provider"]
            else:
                raise ValueError(f"Invalid fallback for role {name!r}")
            uses.append(model_catalog.UpgradeUse("fallback", f"{name}:{index}", spec, owner))
    return uses


def device_uses(saved):
    return [model_catalog.UpgradeUse("scene", f"{scene}:{lane}:{index}", spec)
            for scene, lanes in (saved["table"] or {}).items() for lane, specs in lanes.items()
            for index, spec in enumerate(specs)]


def preview(server, workspace, original, run, models, dismissed):
    project = project_uses(tomllib.loads(original).get("roles", {}))
    device = device_uses(studio_settings.load_scene_mode(server.credentials_path))
    rows = {}
    cache = server.upgrade_slots
    for scope, uses in (("run_only", run), ("project_role", project), ("device_scene", device)):
        for row in model_catalog.model_upgrades(uses, models):
            key = row["fingerprint"]
            if key in dismissed:
                continue
            slots = rows.setdefault(key, {**row, "slots": []})["slots"]
            for slot in row["slots"]:
                area = "project_fallback" if slot["kind"] == "fallback" else scope
                fingerprint = model_catalog.upgrade_fingerprint(area, key, slot)
                token = hashlib.sha256(json.dumps([workspace, fingerprint]).encode()).hexdigest()
                item = dict(slot, scope=area, original_fingerprint=fingerprint, slot_id=token)
                slots.append(item)
                cache.pop(token, None)
                cache[token] = (workspace, key, item)
    # Expired previews fail closed. Keep recent selections for partial retries.
    while len(cache) > 4096:
        del cache[next(iter(cache))]
    return [rows[key] for key in sorted(rows)]


def apply(server, payload, project, models, save_project, edit_failure):
    """Caller holds config_lock. Validate every selection before publishing either store."""
    ids = payload["selected_slot_ids"]
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        raise ValueError("Expected non-empty selected_slot_ids")
    saved = studio_settings.load_scene_mode(server.credentials_path)
    uses = project + device_uses(saved)
    current = {(use.kind, use.id): use for use in uses}
    eligible = {(slot["kind"], slot["id"]): (row["fingerprint"], slot)
                for row in model_catalog.model_upgrades(uses, models) for slot in row["slots"]}
    stale = 409, {"error": "Upgrade preview changed. Refresh before applying.", "changed": []}
    results, changed, edits, scenes = [], [], [], []
    for token in dict.fromkeys(ids):
        entry = server.upgrade_slots.get(token)
        if not entry or entry[0] != {"path": str(server.repo_path), "generation": server.workspace_generation}:
            return stale
        _, key, slot = entry
        scope = slot["scope"]
        result = {"slot_id": token, "scope": scope, "status": "pending"}
        results.append(result)
        if scope == "run_only":
            continue  # Caller owns the unsaved lineup.
        position = slot["kind"], slot["id"]
        use = current.get(position)
        if use is None:
            return stale
        provider = model_catalog.split_spec(use.spec, use.provider)[0]
        if use.spec == slot["to_spec"] and key.startswith(f"model-upgrade:{provider}:"):
            result["status"] = "applied"
            continue
        if position not in eligible or model_catalog.upgrade_fingerprint(scope, *eligible[position]) != slot["original_fingerprint"]:
            return stale
        if scope == "device_scene":
            scene, lane, index = slot["id"].split(":")
            saved["table"][scene][lane][int(index)] = slot["to_spec"]
            scenes.append((key, result, slot))
        else:
            edits.append((key, result, slot))

    # Saving a scene deduplicates its lane. Reject collisions before a project
    # write, since shifting subsequent positions would invalidate a retry.
    if scenes and any(len(specs) != len(set(specs)) for lanes in saved["table"].values()
                      for specs in lanes.values()):
        return 409, {"error": "Upgrade would duplicate a scene target", "changed": []}

    for batch in (edits, scenes):
        if not batch:
            continue
        try:
            if batch is edits:
                save_project([slot for _, _, slot in edits])
            else:
                studio_settings.save_scene_mode(server.credentials_path, saved["state"], saved["table"])
        except (edit_failure, OSError, ValueError, KeyError, TypeError) as exc:
            message = exc.args[1]["error"] if isinstance(exc, edit_failure) else str(exc)
            for _, result, _ in batch:
                result.update(status="failed", error=message)
            break
        for key, result, _ in batch:
            result["status"] = "applied"
            if key not in changed:
                changed.append(key)
    return 200, {"results": results, "changed": changed}
