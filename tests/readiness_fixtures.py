"""Offline readiness data for launches that test behavior after preflight.

Use ``self.enterContext(all_ready_host())`` in a unittest that launches a run.
Use ``make_readiness_snapshot(cfg, not_ready={"claude_sub"})`` to exercise an
unavailable provider in a pure preflight test.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from vibebaton import cli_registry, credentials, workflow_recommend
from vibebaton.config import BatonConfig
from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot


def make_readiness_snapshot(cfg: BatonConfig, *, not_ready: Iterable[str] = ()) -> ReadinessSnapshot:
    """Mark all configured providers available, with credentials missing for the selected IDs."""
    unavailable = set(not_ready)
    return ReadinessSnapshot(
        providers=tuple(
            ProviderReadiness(name, "http" if provider.type == "http" else "cli", True, name not in unavailable)
            for name, provider in cfg.providers.items()
        ),
        required_roles=tuple(cfg.roles),
    )


def _all_ready_scan(
    repo_path: Path,
    cfg: BatonConfig | None = None,
    credentials_path: Path | None = None,
    *,
    registry: cli_registry.CliRegistry | None = None,
    max_age_sec: float = 0.0,
) -> cli_registry.CliScanResult:
    drivers = (registry or cli_registry.load_cli_registry())["drivers"]
    return {
        "drivers": [
            {"id": driver["id"], "status": "ready", "binary_path": f"/fake/bin/{driver['binary']}",
             "version": "1", "prereq_missing": [], "reason_en": "Ready.", "reason_zh": "已就绪。",
             "auth_verified": True}
            for driver in drivers
        ],
        "http_api_keys_present": sorted({
            provider.api_key_env for provider in cfg.providers.values()
            if provider.type == "http" and provider.api_key_env
        }) if cfg is not None else [],
        "scanned_at": 1.0,
    }


def _ready_probe(cfg: BatonConfig, *, provider: str = "", **_: object) -> credentials.ProbeResult:
    return {"ok": True, "provider": provider, "detail": "Ready.", "latency_ms": 0.0, "install_hint": ""}


@contextmanager
def all_ready_host() -> Iterator[None]:
    """Stub host I/O and retain the real snapshot's catalog and lineup metadata."""
    from vibebaton import web_server

    build_snapshot = workflow_recommend.build_readiness_snapshot

    def build_all_ready(
        repo_path: Path, cfg: BatonConfig, credentials_path: Path | None = None, **kwargs: Any,
    ) -> ReadinessSnapshot:
        snapshot = build_snapshot(repo_path, cfg, credentials_path, **kwargs)
        return replace(snapshot, providers=make_readiness_snapshot(cfg).providers)

    with (
        patch.object(cli_registry, "scan_host_clis", side_effect=_all_ready_scan),
        patch.object(credentials, "probe_role_or_provider", side_effect=_ready_probe),
        patch.object(workflow_recommend, "build_readiness_snapshot", side_effect=build_all_ready),
        patch.object(web_server, "build_readiness_snapshot", side_effect=build_all_ready),
    ):
        yield
