"""00_PANEL: concurrent read-only specialist consultation followed by synthesis.

Contract (M1-T1), implemented in M1-T3. The types, names and payload keys
below are frozen so the engine, report, case export and tests can build on them.

Artifacts
    ``<run_dir>/panel/<member_id>.md``  one transcript per specialist
    ``<run_dir>/panel/master_spec.md``  synthesizer output handed to 01_PLAN
    where ``run_dir`` is ``.baton/runs/<run_id>``.

Provider invocation
    ``invoke_provider`` is awaited with keyword arguments only::

        await invoke_provider(
            provider="claude_sub",          # ProviderConfig name or "host_native"
            model="opus@high",
            prompt="...",                   # full prompt text, template already applied
            artifact_key="panel_<member_id>",  # "panel_synthesizer" for synthesis
            fallback=[FallbackTarget(...)],
            cwd=repo_path,                  # read access only: no worktree, no write tools
        ) -> CLIResult

    The caller owns quota cooldowns, concurrency slots and fallback walking.
    Raising an exception, or returning a CLIResult whose ``status`` is not
    ``"ok"``, marks that call failed.

Events (``store.log_event(run_id, kind, payload=...)``)
    PANEL_STARTED          member_count, run_id
    PANEL_MEMBER_COMPLETED member_id, perspective, provider, model, ok,
                           tokens_in, tokens_out, cost_usd, elapsed_sec,
                           preview, output_path, error
    PANEL_SYNTHESIZED      member_count, succeeded_count, provider, model,
                           tokens_in, tokens_out, cost_usd, elapsed_sec,
                           preview, master_spec_path

    ``preview`` is a truncated, display-safe excerpt; full text lives only in
    the artifact files. ``output_path`` and ``master_spec_path`` are strings
    (empty when nothing was written). ``error`` is an empty string on success.
    ``tokens_in`` / ``tokens_out`` / ``cost_usd`` come from the provider result's
    ``prompt_tokens`` / ``completion_tokens`` / ``cost_usd``.

Failure policy
    A failed member is recorded and skipped. ``PanelPhaseError`` is raised when
    zero members succeed or the synthesizer fails.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .cli_runner import CLIResult
from .config import BatonConfig, FallbackTarget, PanelMemberConfig, PanelSettings, build_model_catalog
from .db import StateStore
from .model_catalog import (
    EFFORT_LEVELS, TIER_RECOMMENDATIONS, ModelCatalogEntry, allowed_efforts, get_model_catalog, normalize_spec_string,
)
from .panel_ranking import model_rank, read_panel_ranking, resolve_ranking_cache_path


PANEL_STARTED = "panel_started"
PANEL_MEMBER_COMPLETED = "panel_member_completed"
PANEL_SYNTHESIZED = "panel_synthesized"
STAGE_PANEL = "00_PANEL"

InvokeProvider = Callable[..., Awaitable[CLIResult]]

PREVIEW_LIMIT = 600
DEFAULT_PERSPECTIVES: tuple[tuple[str, str], ...] = (
    ("ux", "UX & Copy"),
    ("visual", "Visual & Structure"),
    ("safety", "Source & Safety"),
)
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class PanelMemberResult:
    member_id: str
    perspective: str
    provider: str
    model: str
    ok: bool
    output_path: str = ""
    preview: str = ""
    error: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float | None = None
    elapsed_sec: float = 0.0


@dataclass
class PanelPhaseResult:
    member_count: int
    succeeded_count: int
    elapsed_sec: float
    master_spec_path: str
    master_spec_text: str
    members: list[PanelMemberResult] = field(default_factory=list)


class PanelPhaseError(RuntimeError):
    """Raised when no specialist succeeds or synthesis fails."""


def _preview(text: str, limit: int = PREVIEW_LIMIT) -> str:
    """Collapse whitespace and cap at ``limit`` characters (ellipsis included)."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _render(template: str, values: dict[str, str]) -> str:
    """Replace ``{{name}}`` placeholders in one pass; unknown names are left as-is."""
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def _load_template(prompt_file: str, repo_path: Path) -> str:
    for base in (repo_path, _PACKAGE_ROOT):
        path = base / prompt_file
        if path.is_file():
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError(f"Panel prompt template not found: {prompt_file}")


def _role_fallback(cfg: BatonConfig, provider: str, model: str) -> list[FallbackTarget]:
    """Reuse the fallback chain of the first role configured with the same target."""
    for role in cfg.roles.values():
        if (role.provider, role.model) == (provider, model):
            return list(role.fallback)
    return []


def build_default_panel_settings(cfg: BatonConfig) -> PanelSettings:
    """Return ``cfg.panel`` when it has members, else derive a panel from configured providers.

    Used when ``--mode panel`` runs without an explicit ``[panel]`` section.
    Deterministic: the same config always yields the same members in the same order.
    Each provider (config order) contributes one model: its first standard-tier
    role model, else its first role model. Perspectives are assigned round-robin
    over those picks; the synthesizer is the first eco, else standard, model.
    """
    if cfg.panel.members:
        return cfg.panel

    catalog = build_model_catalog(cfg)
    picks: list[tuple[str, str]] = []
    for provider in cfg.providers:
        models = [cap for cap in catalog if cap.provider == provider]
        chosen = next((cap for cap in models if cap.cost_tier == "standard"), models[0] if models else None)
        if chosen is not None:
            picks.append((chosen.provider, chosen.model))
    if not picks and cfg.providers:
        # Providers exist but no role references them: use the default synthesizer model name.
        picks.append((next(iter(cfg.providers)), PanelSettings().synthesizer_model))
    if not picks:
        return cfg.panel

    members = []
    for index, (member_id, perspective) in enumerate(DEFAULT_PERSPECTIVES):
        provider, model = picks[index % len(picks)]
        fallback = [FallbackTarget(p, m) for p, m in picks if (p, m) != (provider, model)]
        members.append(PanelMemberConfig(member_id, perspective, provider, model, fallback=fallback))

    synth = next(
        ((cap.provider, cap.model) for tier in ("eco", "standard") for cap in catalog if cap.cost_tier == tier),
        picks[0],
    )
    return replace(
        cfg.panel, enabled=True, synthesizer_provider=synth[0], synthesizer_model=synth[1], members=members
    )


def _usage(res: CLIResult | None) -> dict[str, Any]:
    if res is None:
        return {"tokens_in": 0, "tokens_out": 0, "cost_usd": None}
    return {"tokens_in": int(res.prompt_tokens), "tokens_out": int(res.completion_tokens), "cost_usd": res.cost_usd}


def _failure_reason(res: CLIResult) -> str:
    return _preview(f"{res.status} (exit {res.exit_code}): {res.stderr or res.text}", 300)


async def run_panel_phase(
    *,
    cfg: BatonConfig,
    settings: PanelSettings,
    store: StateStore,
    run_id: str,
    repo_path: Path,
    rfc_text: str,
    invoke_provider: InvokeProvider,
    run_dir: Path,
    log: Callable[[str], Any] | None = None,
) -> PanelPhaseResult:
    """Consult every panel member concurrently, then synthesize ``master_spec.md``.

    Members run under ``asyncio.Semaphore(settings.max_concurrency)`` and must
    never modify ``repo_path``. Emits PANEL_STARTED, one PANEL_MEMBER_COMPLETED
    per member, then PANEL_SYNTHESIZED. Raises PanelPhaseError when zero members
    succeed or synthesis fails.
    """

    def _log(message: str) -> None:
        if log is not None:
            log(message)

    started = time.monotonic()
    panel_dir = run_dir / "panel"
    panel_dir.mkdir(parents=True, exist_ok=True)
    members = list(settings.members)
    store.log_event(
        run_id, PANEL_STARTED, actor="panel", message=f"Panel started with {len(members)} specialists",
        payload={"member_count": len(members), "run_id": run_id},
    )
    semaphore = asyncio.Semaphore(max(1, settings.max_concurrency))

    async def consult(member: PanelMemberConfig) -> PanelMemberResult:
        result = PanelMemberResult(member.id, member.perspective, member.provider, member.model, ok=False)
        t0 = time.monotonic()
        res: CLIResult | None = None
        try:
            prompt = _render(
                _load_template(member.prompt_file, repo_path),
                {"repo_path": str(repo_path), "perspective": member.perspective, "rfc": rfc_text},
            )
            async with semaphore:
                res = await invoke_provider(
                    provider=member.provider,
                    model=member.model,
                    prompt=prompt,
                    artifact_key=f"panel_{member.id}",
                    fallback=list(member.fallback),
                    cwd=repo_path,
                )
            if res.status != "ok":
                result.error = _failure_reason(res)
            else:
                output = panel_dir / f"{member.id}.md"
                output.write_text(res.text, encoding="utf-8", newline="")
                result.ok = True
                result.output_path = str(output)
                result.preview = _preview(res.text)
        except Exception as exc:  # noqa: BLE001 - one specialist must not sink the panel
            result.error = _preview(f"{type(exc).__name__}: {exc}", 300)
        result.elapsed_sec = round(time.monotonic() - t0, 3)
        usage = _usage(res)
        result.tokens_in, result.tokens_out, result.cost_usd = usage["tokens_in"], usage["tokens_out"], usage["cost_usd"]
        _log(f"[panel] {member.id} ({member.provider}/{member.model}) {'ok' if result.ok else 'failed: ' + result.error}")
        store.log_event(
            run_id, PANEL_MEMBER_COMPLETED, actor=f"panel:{member.id}",
            message=f"Panel specialist {member.id} {'completed' if result.ok else 'failed'}",
            payload={
                "member_id": member.id, "perspective": member.perspective, "provider": member.provider,
                "model": member.model, "ok": result.ok, **usage, "elapsed_sec": result.elapsed_sec,
                "preview": result.preview, "output_path": result.output_path, "error": result.error,
            },
        )
        return result

    gathered = await asyncio.gather(*(consult(m) for m in members), return_exceptions=True)
    results: list[PanelMemberResult] = []
    for member, item in zip(members, gathered):
        if isinstance(item, BaseException):  # consult() records Exceptions itself; this covers the rest
            item = PanelMemberResult(
                member.id, member.perspective, member.provider, member.model, ok=False, error=_preview(repr(item), 300)
            )
        results.append(item)
    succeeded = [r for r in results if r.ok]
    if not succeeded:
        raise PanelPhaseError(f"No panel specialist succeeded ({len(members)} attempted)")

    reports = "\n\n".join(
        f"### {r.perspective} ({r.member_id}, {r.provider}/{r.model})\n\n"
        + Path(r.output_path).read_text(encoding="utf-8").strip()
        for r in succeeded
    )
    rules = "\n".join(f"- {rule}" for rule in settings.arbitration_rules)
    provider, model = settings.synthesizer_provider, settings.synthesizer_model
    try:
        prompt = _render(
            _load_template(settings.synthesizer_prompt_file, repo_path),
            {"rfc": rfc_text, "reports": reports, "arbitration_rules": rules},
        )
        res = await invoke_provider(
            provider=provider,
            model=model,
            prompt=prompt,
            artifact_key="panel_synthesizer",
            fallback=_role_fallback(cfg, provider, model),
            cwd=repo_path,
        )
    except Exception as exc:
        raise PanelPhaseError(f"Panel synthesizer {provider}/{model} failed: {exc}") from exc
    if res.status != "ok":
        raise PanelPhaseError(f"Panel synthesizer {provider}/{model} failed: {_failure_reason(res)}")

    master_spec = panel_dir / "master_spec.md"
    master_spec.write_text(res.text, encoding="utf-8", newline="")
    elapsed = round(time.monotonic() - started, 3)
    _log(f"[panel] synthesized master spec from {len(succeeded)}/{len(members)} reports")
    store.log_event(
        run_id, PANEL_SYNTHESIZED, actor="panel:synthesizer",
        message=f"Panel synthesized master spec from {len(succeeded)}/{len(members)} reports",
        payload={
            "member_count": len(members), "succeeded_count": len(succeeded), "provider": provider, "model": model,
            **_usage(res), "elapsed_sec": elapsed, "preview": _preview(res.text),
            "master_spec_path": str(master_spec),
        },
    )
    return PanelPhaseResult(
        member_count=len(members), succeeded_count=len(succeeded), elapsed_sec=elapsed,
        master_spec_path=str(master_spec), master_spec_text=res.text, members=results,
    )


# ---- Panel picked from the providers that are ready (Studio launches) ---------------------------------

# The members ``baton.example.toml`` ships. A config that still lists exactly these was not written
# by the user, so the panel is picked from the ready providers instead.
SHIPPED_DEFAULT_MEMBERS: tuple[tuple[str, str, str, str], ...] = (
    ("ux_copy", "UX & Copy", "claude_sub", "opus@high"),
    ("visual_structure", "Visual & Structure", "gemini_http", "gemini-4-neon@high"),
    ("source_safety", "Source & Safety", "codex_sub", "gpt-6.2-sol@max"),
)
PANEL_NEEDS_TWO_MODELS = "panel_needs_two_models"
PANEL_CUSTOM_UNAVAILABLE = "panel_custom_unavailable"
PANEL_CUSTOM_SAME_MODEL = "panel_custom_same_model"
_UNRANKED = 10**6


def panel_is_customized(cfg: BatonConfig) -> bool:
    """True when ``[panel]`` lists members other than the shipped defaults."""
    members = tuple((m.id, m.perspective, m.provider, m.model) for m in cfg.panel.members)
    return bool(members) and members != SHIPPED_DEFAULT_MEMBERS


def panel_effort(allowed: Sequence[str]) -> str:
    """Medium when the tool offers it, else the nearest level above it, else the nearest below ("" when none)."""
    order = [level["id"] for level in EFFORT_LEVELS]
    known = sorted((effort for effort in allowed if effort in order), key=order.index)
    if not known:
        return ""
    middle = order.index("medium")
    return next((effort for effort in known if order.index(effort) >= middle), known[-1])


def _spec(entry: ModelCatalogEntry, provider: str) -> str:
    effort = panel_effort(allowed_efforts(entry, provider))
    return f"{entry['id']}@{effort}" if effort else entry["id"]


def build_auto_panel_settings(
    cfg: BatonConfig,
    ready_providers: Sequence[str],
    models: Sequence[ModelCatalogEntry],
    ranking: Mapping[str, Any] | None = None,
) -> PanelSettings | None:
    """A panel from the ready providers; None when they offer fewer than two different models.

    Each perspective takes the best model on its Arena board (``panel_ranking``) from a model family no
    earlier perspective used; once every family is used, the best model not picked yet; with only two
    models, the best one again. A model without a rank comes after the ranked ones, in catalog order
    (providers as the L1 recommendations list them, then each family's own rank). Deterministic for the
    same inputs. The configured synthesizer is kept while its provider is ready; otherwise the cheapest
    tier a ready provider offers is used.
    """
    ready = list(dict.fromkeys(ready_providers))
    preferred = [pid for rec in TIER_RECOMMENDATIONS["L1"] for pid in rec["providers"]]
    provider_order = {pid: index for index, pid in enumerate(dict.fromkeys([*preferred, *ready]))}
    candidates = [
        (provider, entry) for provider in ready for entry in models
        if provider in entry["providers"] and entry["status"] == "latest"
    ]
    if len({entry["id"] for _, entry in candidates}) < 2:
        return None

    def catalog_order(candidate: tuple[str, ModelCatalogEntry]) -> tuple[int, int, str]:
        provider, entry = candidate
        return provider_order[provider], entry["rank"], entry["id"]

    perspectives = [(m.id, m.perspective, m.prompt_file) for m in cfg.panel.members] or [
        (member_id, perspective, PanelMemberConfig.prompt_file) for member_id, perspective in DEFAULT_PERSPECTIVES
    ]
    picks: list[tuple[str, ModelCatalogEntry]] = []
    for _, perspective, _ in perspectives:
        pool = sorted(candidates, key=lambda c: (model_rank(ranking, perspective, c[1]) or _UNRANKED, catalog_order(c)))
        families = {entry["family"] for _, entry in picks}
        chosen = {entry["id"] for _, entry in picks}
        picks.append(
            next((c for c in pool if c[1]["family"] not in families), None)
            or next((c for c in pool if c[1]["id"] not in chosen), None)
            or pool[0]
        )
    targets = list(dict.fromkeys((provider, _spec(entry, provider)) for provider, entry in picks))
    members = [
        PanelMemberConfig(
            member_id, perspective, provider, _spec(entry, provider), prompt_file,
            # A specialist that fails falls back to the other picks.
            fallback=[FallbackTarget(*target) for target in targets if target != (provider, _spec(entry, provider))],
        )
        for (member_id, perspective, prompt_file), (provider, entry) in zip(perspectives, picks)
    ]

    synth_provider, synth_model = cfg.panel.synthesizer_provider, cfg.panel.synthesizer_model
    if synth_provider not in ready or not synth_model.strip():
        cost = {"eco": 0, "standard": 1, "flagship": 2}
        provider, entry = min(candidates, key=lambda c: (cost[c[1]["cost_tier"]], catalog_order(c)))
        synth_provider, synth_model = provider, _spec(entry, provider)
    return replace(
        cfg.panel, enabled=True, synthesizer_provider=synth_provider, synthesizer_model=synth_model, members=members,
    )


def resolve_panel(
    cfg: BatonConfig,
    ready_providers: Sequence[str],
    models: Sequence[ModelCatalogEntry],
    ranking: Mapping[str, Any] | None = None,
) -> tuple[PanelSettings, str | None, dict[str, Any] | None]:
    """``(settings, error, plan)`` for a Studio launch.

    Members the user wrote in ``[panel]`` are used as written. Otherwise the panel is picked from the
    ready providers; with fewer than two models to pick from, ``error`` is ``PANEL_NEEDS_TWO_MODELS``
    and there is no plan. ``plan`` is what the launch records and the engine then runs.
    """
    if panel_is_customized(cfg):
        return cfg.panel, None, panel_plan(cfg.panel, "config", None)
    auto = build_auto_panel_settings(cfg, ready_providers, models, ranking)
    if auto is None:
        return (cfg.panel if cfg.panel.members else build_default_panel_settings(cfg)), PANEL_NEEDS_TWO_MODELS, None
    ranked = bool(ranking) and any(
        model_rank(ranking, member.perspective, entry) is not None
        for member in auto.members for entry in models if entry["id"] == member.model.partition("@")[0]
    )
    return auto, None, panel_plan(auto, "auto", str(ranking.get("as_of") or "") if ranked and ranking else None)


def resolve_cli_panel_settings(
    cfg: BatonConfig,
    *,
    auto_team_override: bool | None = None,
    ready_providers: Sequence[str] | None = None,
    models: Sequence[ModelCatalogEntry] | None = None,
    ranking: Mapping[str, Any] | None = None,
    last_used_panelists: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[PanelSettings, dict[str, Any]]:
    """Resolve panel specialists for a CLI ``--mode panel`` run.

    Priority: ``auto_team_override`` (--auto-panel / --no-auto-panel) > ``cfg.panel.auto_team`` (default True).
    When auto-team is off, prefer configured members, then a valid saved lineup, then provider-derived defaults.
    """
    use_auto = cfg.panel.auto_team if auto_team_override is None else auto_team_override
    if not use_auto and cfg.panel.members:
        return cfg.panel, panel_plan(cfg.panel, "config", None)

    providers = list(ready_providers) if ready_providers is not None else list(cfg.providers.keys())
    catalog_models = list(models) if models is not None else list(get_model_catalog()["models"])
    if not use_auto:
        settings = build_default_panel_settings(cfg)
        if last_used_panelists:
            restored = _restore_cli_panel(settings, last_used_panelists, providers, catalog_models)
            if restored is not None:
                return restored
        return settings, panel_plan(settings, "config", None)

    board = ranking if ranking is not None else read_panel_ranking(resolve_ranking_cache_path())
    auto = build_auto_panel_settings(cfg, providers, catalog_models, board)
    if auto is None:
        if auto_team_override is True or not cfg.panel.members:
            raise PanelPhaseError(
                "Panel auto-team requires at least two distinct ready models. "
                "Configure [[panel.members]] with auto_team = false (or pass --no-auto-panel), "
                "or run without --mode panel."
            )
        return cfg.panel, panel_plan(cfg.panel, "config", None)

    ranked = bool(board) and any(
        model_rank(board, member.perspective, entry) is not None
        for member in auto.members for entry in catalog_models if entry["id"] == member.model.partition("@")[0]
    )
    as_of = str(board.get("as_of") or "") if ranked and board else None
    return auto, panel_plan(auto, "auto", as_of)


def _restore_cli_panel(
    base: PanelSettings,
    saved: Sequence[Mapping[str, Any]],
    providers: Sequence[str],
    models: Sequence[ModelCatalogEntry],
) -> tuple[PanelSettings, dict[str, Any]] | None:
    choices = []
    for member in saved:
        norm = normalize_spec_string(str(member.get("model", "")), models, str(member.get("provider", "")))
        choices.append({"id": member.get("id"), "provider": norm["provider"], "model": norm["spec"]})
    try:
        plan, error = customize_panel_plan(panel_plan(base, "last_used", None), choices, providers, models)
    except ValueError:
        # A saved lineup may belong to a different set of perspectives.
        return None
    if error is not None or plan is None:
        return None
    settings = panel_settings_from_plan(base, plan)
    return (settings, {**plan, "source": "last_used"}) if settings is not None else None


def panel_plan(settings: PanelSettings, source: str, ranking_as_of: str | None) -> dict[str, Any]:
    """The panel as a launch records it (JSON-safe)."""
    return {
        "source": source,
        "ranking_as_of": ranking_as_of or None,
        "synthesizer_provider": settings.synthesizer_provider,
        "synthesizer_model": settings.synthesizer_model,
        "members": [
            {
                "id": m.id, "perspective": m.perspective, "provider": m.provider, "model": m.model,
                "prompt_file": m.prompt_file,
                "fallback": [{"provider": t.provider, "model": t.model} for t in m.fallback],
            }
            for m in settings.members if m.provider and m.model.strip()
        ],
    }


def panel_settings_from_plan(base: PanelSettings, plan: Any) -> PanelSettings | None:
    """The settings a recorded plan describes; None when the record is missing or malformed."""
    try:
        members = [
            PanelMemberConfig(
                str(m["id"]), str(m["perspective"]), str(m["provider"]), str(m["model"]),
                str(m.get("prompt_file") or PanelMemberConfig.prompt_file),
                fallback=[FallbackTarget(str(t["provider"]), str(t["model"])) for t in m.get("fallback") or []],
            )
            for m in plan["members"]
        ]
        synthesizer = str(plan["synthesizer_provider"]), str(plan["synthesizer_model"])
    except (KeyError, TypeError, AttributeError):
        return None
    if not members or not all(synthesizer):
        return None
    return replace(base, enabled=True, synthesizer_provider=synthesizer[0], synthesizer_model=synthesizer[1],
                   members=members)


def customize_panel_plan(
    plan: Mapping[str, Any],
    choices: Any,
    ready_providers: Sequence[str],
    models: Sequence[ModelCatalogEntry],
) -> tuple[dict[str, Any] | None, str | None]:
    """``plan`` with the specialists the user chose for this run: ``(plan, error)``.

    ``choices`` names every specialist of ``plan`` once as ``{"id", "provider", "model"}``; the perspectives,
    prompts and synthesizer stay as planned. A choice must be a ready provider with a catalog model it
    offers (and an effort that tool takes), else ``PANEL_CUSTOM_UNAVAILABLE``; the specialists must not all
    be the same model, else ``PANEL_CUSTOM_SAME_MODEL``. A malformed ``choices`` raises ``ValueError``.
    """
    if not isinstance(choices, list) or not all(
        isinstance(choice, dict) and all(isinstance(choice.get(key), str) for key in ("id", "provider", "model"))
        for choice in choices
    ):
        raise ValueError("panelists must be a list of {id, provider, model}")
    chosen = {choice["id"]: (choice["provider"], choice["model"].strip()) for choice in choices}
    members = plan["members"]
    if len(chosen) != len(choices) or set(chosen) != {member["id"] for member in members}:
        raise ValueError("panelists must name each specialist of this panel once")
    catalog = {entry["id"]: entry for entry in models}
    for provider, spec in chosen.values():
        model_id, _, effort = spec.partition("@")
        entry = catalog.get(model_id)
        if (provider not in ready_providers or entry is None or provider not in entry["providers"]
                or (effort and effort not in allowed_efforts(entry, provider))):
            return None, PANEL_CUSTOM_UNAVAILABLE
    if len(members) > 1 and len({spec.partition("@")[0] for _, spec in chosen.values()}) < 2:
        return None, PANEL_CUSTOM_SAME_MODEL
    targets = list(dict.fromkeys(chosen[member["id"]] for member in members))
    return {
        **plan, "source": "custom", "ranking_as_of": None,
        "members": [
            {
                **member, "provider": chosen[member["id"]][0], "model": chosen[member["id"]][1],
                # A specialist that fails falls back to the other choices.
                "fallback": [{"provider": provider, "model": spec} for provider, spec in targets
                             if (provider, spec) != chosen[member["id"]]],
            }
            for member in members
        ],
    }, None
