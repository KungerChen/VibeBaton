"""Silent desktop launcher, startup splash screen, and restart helper for VibeBaton Studio."""

from __future__ import annotations

import argparse
from contextlib import suppress
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from . import studio_settings, studio_storage, web_auth
from .studio_build import needs_web_build, record_web_build, web_inputs, web_packages_match
from .studio_startup import LAUNCH_ENV, LAUNCH_HEADER, runtime_snapshot, startup_proof, system_animates
from .cli_runner import _which_without_curdir
from .credentials import default_credentials_path
from .desktop_app import launch_studio_window

class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


# The launch handshake must always go to this machine, even if a proxy is configured.
urlopen = build_opener(ProxyHandler({}), _NoRedirectHandler()).open

_SPLASH_TEMPLATE = """<!doctype html>
<html lang="en" data-motion="__MOTION__">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>VibeBaton Studio</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f6f7f9;
      --card: #ffffff;
      --glass: rgba(255, 255, 255, 0.78);
      --text: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --accent: #2563eb;
      --accent-2: #7c3aed;
      --accent-glow: rgba(37, 99, 235, 0.24);
      --track: rgba(148, 163, 184, 0.22);
      --grid: rgba(15, 23, 42, 0.06);
      --danger: #dc2626;
      --danger-glow: rgba(220, 38, 38, 0.22);
      --success: #16a34a;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0b0e14;
        --card: #151922;
        --glass: rgba(21, 25, 34, 0.78);
        --text: #f1f5f9;
        --muted: #94a3b8;
        --border: rgba(148, 163, 184, 0.16);
        --accent: #60a5fa;
        --accent-2: #a78bfa;
        --accent-glow: rgba(96, 165, 250, 0.28);
        --track: rgba(148, 163, 184, 0.16);
        --grid: rgba(241, 245, 249, 0.05);
        --danger: #f87171;
        --danger-glow: rgba(248, 113, 113, 0.25);
        --success: #4ade80;
      }
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      height: 100%;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }

    /* Motion mode switching: pure CSS so first paint has zero layout flash */
    .splash-rich {
      display: grid;
      place-items: center;
      position: relative;
      min-height: 100%;
      padding: 24px;
      overflow: hidden;
    }
    .splash-simple {
      display: none;
      place-items: center;
      min-height: 100%;
      padding: 24px;
    }
    html[data-motion="reduced"] .splash-rich { display: none; }
    html[data-motion="reduced"] .splash-simple { display: grid; }
    @media (prefers-reduced-motion: reduce) {
      html[data-motion="system"] .splash-rich { display: none; }
      html[data-motion="system"] .splash-simple { display: grid; }
      html[data-motion="system"] .splash__bar {
        animation: none;
        width: 100%;
        opacity: 0.45;
      }
    }
    html[data-motion="reduced"] .splash__bar {
      animation: none;
      width: 100%;
      opacity: 0.45;
    }

    /* Upgraded animated stage (.splash-rich) */
    .stage__grid {
      position: absolute;
      inset: 0;
      background-image: radial-gradient(var(--grid) 1px, transparent 1px);
      background-size: 24px 24px;
      mask-image: radial-gradient(circle at 50% 45%, #000 18%, transparent 72%);
      -webkit-mask-image: radial-gradient(circle at 50% 45%, #000 18%, transparent 72%);
      pointer-events: none;
    }
    .stage__orb {
      position: absolute;
      width: 420px;
      height: 420px;
      border-radius: 50%;
      filter: blur(72px);
      opacity: 0.55;
      pointer-events: none;
      will-change: transform;
    }
    .stage__orb--a {
      background: radial-gradient(circle, var(--accent-glow), transparent 68%);
      top: calc(50% - 290px);
      left: calc(50% - 310px);
      animation: orb-drift-a 11s ease-in-out infinite alternate;
    }
    .stage__orb--b {
      background: radial-gradient(circle, color-mix(in srgb, var(--accent-2) 28%, transparent), transparent 68%);
      bottom: calc(50% - 290px);
      right: calc(50% - 310px);
      animation: orb-drift-b 13s ease-in-out infinite alternate;
    }
    .splash-rich[data-error="true"] .stage__orb--a,
    .splash-rich[data-error="true"] .stage__orb--b {
      background: radial-gradient(circle, var(--danger-glow), transparent 68%);
      animation-play-state: paused;
    }

    .rich-card {
      position: relative;
      z-index: 1;
      width: min(440px, 100%);
      padding: 36px 32px 30px;
      border-radius: 22px;
      border: 1px solid var(--border);
      background: var(--glass);
      backdrop-filter: blur(20px) saturate(140%);
      -webkit-backdrop-filter: blur(20px) saturate(140%);
      box-shadow: 0 24px 64px rgba(0, 0, 0, 0.16), inset 0 1px 0 rgba(255, 255, 255, 0.08);
      text-align: center;
      transition: transform 280ms cubic-bezier(0.22, 1, 0.36, 1), opacity 280ms ease;
    }
    .splash-rich[data-ready="true"] .rich-card {
      transform: scale(1.015);
    }

    .emblem-wrap {
      position: relative;
      width: 88px;
      height: 88px;
      margin: 0 auto 20px;
      display: grid;
      place-items: center;
    }
    .emblem-pulse {
      position: absolute;
      inset: 0;
      border-radius: 26px;
      border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
      animation: pulse-ring 2.6s cubic-bezier(0.16, 1, 0.3, 1) infinite;
      pointer-events: none;
    }
    .emblem-pulse--delay {
      animation-delay: 1.3s;
    }
    .splash-rich[data-error="true"] .emblem-pulse {
      border-color: color-mix(in srgb, var(--danger) 45%, transparent);
      animation: none;
      opacity: 0;
    }
    .emblem-halo {
      position: absolute;
      inset: -2px;
      border-radius: 24px;
      padding: 2px;
      background: conic-gradient(
        from 0deg,
        transparent 0deg 210deg,
        var(--accent) 275deg,
        var(--accent-2) 330deg,
        transparent 360deg
      );
      -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
      -webkit-mask-composite: xor;
      mask-composite: exclude;
      animation: spin-halo 3.4s linear infinite;
    }
    .splash-rich[data-error="true"] .emblem-halo {
      background: conic-gradient(from 0deg, var(--danger), color-mix(in srgb, var(--danger) 35%, transparent), var(--danger));
      animation-play-state: paused;
    }
    .splash-rich[data-ready="true"] .emblem-halo {
      background: conic-gradient(from 0deg, var(--accent), var(--success), var(--accent));
      animation-duration: 1.2s;
    }
    .emblem {
      position: relative;
      width: 84px;
      height: 84px;
      border-radius: 22px;
      display: grid;
      place-items: center;
      background: linear-gradient(
        145deg,
        color-mix(in srgb, var(--accent) 16%, var(--card)),
        color-mix(in srgb, var(--accent-2) 10%, var(--card))
      );
      border: 1px solid var(--border);
      color: var(--accent);
      box-shadow: 0 10px 28px color-mix(in srgb, var(--accent) 18%, transparent);
      transition: transform 280ms cubic-bezier(0.22, 1, 0.36, 1), color 220ms ease;
    }
    .splash-rich[data-ready="true"] .emblem {
      transform: scale(1.06);
    }
    .splash-rich[data-error="true"] .emblem {
      color: var(--danger);
      box-shadow: 0 10px 28px var(--danger-glow);
    }
    .baton-shaft {
      stroke-dasharray: 20;
      stroke-dashoffset: 0;
    }
    .baton-energy {
      stroke: var(--accent-2);
      stroke-dasharray: 7 18;
      animation: baton-flow 1.4s linear infinite;
    }
    .splash-rich[data-error="true"] .baton-energy {
      animation-play-state: paused;
      stroke: var(--danger);
    }
    .baton-node {
      transform-origin: center;
      animation: node-glow 2s ease-in-out infinite alternate;
    }

    .rich-title {
      margin: 0;
      font-size: 21px;
      font-weight: 650;
      letter-spacing: -0.02em;
      background: linear-gradient(110deg, var(--text) 25%, var(--accent) 50%, var(--text) 75%);
      background-size: 220% 100%;
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
      animation: title-shimmer 4.2s ease-in-out infinite;
    }
    .splash-rich[data-error="true"] .rich-title {
      background: none;
      color: var(--text);
      animation: none;
    }

    /* 3-stage relay stepper */
    .stepper {
      margin: 22px 0 18px;
      display: grid;
      grid-template-columns: auto 1fr auto 1fr auto;
      align-items: center;
      gap: 6px;
    }
    .step {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 6px;
      min-width: 68px;
    }
    .step__dot {
      width: 24px;
      height: 24px;
      border-radius: 999px;
      border: 1.5px solid var(--border);
      background: var(--card);
      display: grid;
      place-items: center;
      font-size: 11px;
      font-weight: 600;
      color: var(--muted);
      transition: all 240ms ease;
    }
    .step__label {
      font-size: 11.5px;
      color: var(--muted);
      white-space: nowrap;
      transition: color 240ms ease;
    }
    .step[data-state="active"] .step__dot {
      border-color: var(--accent);
      background: color-mix(in srgb, var(--accent) 16%, var(--card));
      color: var(--accent);
      box-shadow: 0 0 0 4px color-mix(in srgb, var(--accent) 16%, transparent);
    }
    .step[data-state="active"] .step__label {
      color: var(--text);
      font-weight: 600;
    }
    .step[data-state="done"] .step__dot {
      border-color: var(--success);
      background: color-mix(in srgb, var(--success) 16%, var(--card));
      color: var(--success);
    }
    .step[data-state="done"] .step__label {
      color: var(--muted);
    }
    .splash-rich[data-error="true"] .step[data-state="active"] .step__dot {
      border-color: var(--danger);
      color: var(--danger);
      box-shadow: 0 0 0 4px var(--danger-glow);
    }
    .conduit {
      height: 2px;
      margin-bottom: 18px;
      border-radius: 999px;
      background: var(--track);
      overflow: hidden;
      position: relative;
    }
    .conduit::after {
      content: "";
      position: absolute;
      inset: 0;
      background: linear-gradient(90deg, var(--accent), var(--accent-2));
      transform: scaleX(0);
      transform-origin: left center;
      transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1);
    }
    .conduit[data-done="true"]::after {
      transform: scaleX(1);
    }

    .rich-track {
      height: 5px;
      width: 100%;
      border-radius: 999px;
      background: var(--track);
      overflow: hidden;
      position: relative;
    }
    .rich-track[hidden] { display: none; }
    .rich-beam {
      position: absolute;
      inset-block: 0;
      width: 44%;
      border-radius: 999px;
      background: linear-gradient(90deg, transparent, var(--accent), var(--accent-2), transparent);
      box-shadow: 0 0 12px var(--accent-glow);
      animation: beam-sweep 1.35s cubic-bezier(0.4, 0, 0.2, 1) infinite;
    }
    .splash-rich[data-ready="true"] .rich-beam {
      animation: none;
      width: 100%;
      transform: translateX(0);
      background: linear-gradient(90deg, var(--accent), var(--success));
      transition: width 220ms ease;
    }

    .rich-status {
      margin: 14px 0 0;
      min-height: 20px;
      font-size: 13px;
      color: var(--muted);
    }
    .rich-status[data-error="true"] {
      color: var(--danger);
      word-break: break-word;
    }
    .rich-log {
      margin: 10px 0 0;
      font-size: 12px;
      color: var(--muted);
      word-break: break-all;
    }

    @keyframes orb-drift-a {
      0% { transform: translate(0, 0) scale(1); }
      100% { transform: translate(48px, 34px) scale(1.08); }
    }
    @keyframes orb-drift-b {
      0% { transform: translate(0, 0) scale(1); }
      100% { transform: translate(-46px, -30px) scale(1.1); }
    }
    @keyframes spin-halo {
      to { transform: rotate(360deg); }
    }
    @keyframes pulse-ring {
      0% { transform: scale(0.92); opacity: 0.7; }
      100% { transform: scale(1.42); opacity: 0; }
    }
    @keyframes baton-flow {
      from { stroke-dashoffset: 25; }
      to { stroke-dashoffset: 0; }
    }
    @keyframes node-glow {
      0% { opacity: 0.72; }
      100% { opacity: 1; }
    }
    @keyframes title-shimmer {
      0%, 100% { background-position: 100% 0; }
      50% { background-position: 0% 0; }
    }
    @keyframes beam-sweep {
      0% { transform: translateX(-110%); }
      100% { transform: translateX(250%); }
    }

    /* Simple fallback splash (.splash-simple) */
    .splash {
      width: min(380px, 100%);
      padding: 32px 28px;
      border: 1px solid var(--border);
      border-radius: 16px;
      background: var(--card);
      text-align: center;
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.08);
    }
    .splash__logo {
      width: 52px;
      height: 52px;
      margin: 0 auto 16px;
      display: grid;
      place-items: center;
      border-radius: 14px;
      background: color-mix(in srgb, var(--accent) 12%, transparent);
      color: var(--accent);
    }
    .splash__title {
      margin: 0;
      font-size: 18px;
      font-weight: 600;
      letter-spacing: -0.01em;
    }
    .splash__status {
      margin: 10px 0 18px;
      min-height: 20px;
      font-size: 13px;
      color: var(--muted);
    }
    .splash__status[data-error="true"] {
      color: var(--danger);
      word-break: break-word;
    }
    .splash__track {
      height: 4px;
      width: 100%;
      overflow: hidden;
      border-radius: 999px;
      background: var(--track);
    }
    .splash__bar {
      height: 100%;
      width: 42%;
      border-radius: 999px;
      background: var(--accent);
      animation: baton-slide 1.15s ease-in-out infinite;
    }
    .splash__track[hidden] {
      display: none;
    }
    .splash__log {
      margin: 12px 0 0;
      font-size: 12px;
      color: var(--muted);
      word-break: break-all;
    }
    @keyframes baton-slide {
      0% { transform: translateX(-110%); }
      100% { transform: translateX(260%); }
    }
  </style>
</head>
<body>
  <div id="rich-stage" class="splash-rich">
    <div class="stage__grid" aria-hidden="true"></div>
    <div class="stage__orb stage__orb--a" aria-hidden="true"></div>
    <div class="stage__orb stage__orb--b" aria-hidden="true"></div>
    <main class="rich-card" role="status" aria-live="polite">
      <div class="emblem-wrap" aria-hidden="true">
        <div class="emblem-pulse"></div>
        <div class="emblem-pulse emblem-pulse--delay"></div>
        <div class="emblem-halo"></div>
        <div class="emblem">
          <svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path class="baton-shaft" d="M5 17 17 5" />
            <path class="baton-energy" d="M5 17 17 5" />
            <circle class="baton-node" cx="18" cy="4" r="2.2" />
            <circle class="baton-node" cx="5" cy="18" r="2.2" />
          </svg>
        </div>
      </div>
      <h1 class="rich-title">VibeBaton Studio</h1>
      <div class="stepper" aria-hidden="true">
        <div class="step" data-step="0" data-state="active">
          <span class="step__dot">1</span>
          <span class="step__label" data-label="0">Prepare</span>
        </div>
        <div class="conduit" data-conduit="0"></div>
        <div class="step" data-step="1" data-state="pending">
          <span class="step__dot">2</span>
          <span class="step__label" data-label="1">Assets</span>
        </div>
        <div class="conduit" data-conduit="1"></div>
        <div class="step" data-step="2" data-state="pending">
          <span class="step__dot">3</span>
          <span class="step__label" data-label="2">Server</span>
        </div>
      </div>
      <div id="rich-track" class="rich-track"><div class="rich-beam"></div></div>
      <p id="rich-status" class="rich-status">Starting...</p>
      <p id="rich-log" class="rich-log" hidden></p>
    </main>
  </div>

  <div class="splash-simple">
    <main class="splash" role="status" aria-live="polite">
      <div class="splash__logo" aria-hidden="true">
        <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M5 17 17 5" />
          <circle cx="18" cy="4" r="2" />
          <circle cx="5" cy="18" r="2" />
        </svg>
      </div>
      <h1 class="splash__title">VibeBaton Studio</h1>
      <p id="status" class="splash__status">Starting...</p>
      <div id="track" class="splash__track"><div class="splash__bar"></div></div>
      <p id="log" class="splash__log" hidden></p>
    </main>
  </div>

  <script>
    const zh = /^zh\\b/i.test(navigator.language || '');
    const LABELS = {
      starting: zh ? '正在启动 Studio…' : 'Starting Studio...',
      stopping_old: zh ? '正在清理旧服务进程…' : 'Stopping previous instance...',
      checking: zh ? '正在核对本地版本和全量测试防护…' : 'Checking the local build and regression protections...',
      building_web: zh ? '正在构建前端资源…' : 'Building Studio assets...',
      starting_server: zh ? '正在启动本地服务…' : 'Starting local server...',
      ready: zh ? '已就绪，正在进入…' : 'Ready, opening Studio...',
    };
    const STEP_LABELS = zh
      ? ['准备环境', '构建资源', '启动服务']
      : ['Prepare', 'Assets', 'Server'];
    document.querySelectorAll('[data-label]').forEach((el) => {
      const idx = Number(el.getAttribute('data-label'));
      if (STEP_LABELS[idx]) el.textContent = STEP_LABELS[idx];
    });

    const richStage = document.getElementById('rich-stage');
    const richStatusEl = document.getElementById('rich-status');
    const richTrackEl = document.getElementById('rich-track');
    const richLogEl = document.getElementById('rich-log');
    const statusEl = document.getElementById('status');
    const trackEl = document.getElementById('track');
    const logEl = document.getElementById('log');
    const steps = Array.from(document.querySelectorAll('.step'));
    const conduits = Array.from(document.querySelectorAll('.conduit'));

    function setText(text) {
      statusEl.textContent = text;
      richStatusEl.textContent = text;
    }

    function updateStepper(phase) {
      let activeIdx = 0;
      if (phase === 'building_web' || phase === 'checking') activeIdx = 1;
      else if (phase === 'starting_server' || phase === 'stopping_old') activeIdx = 2;
      else if (phase === 'ready') activeIdx = 3;

      steps.forEach((step, idx) => {
        const dot = step.querySelector('.step__dot');
        if (idx < activeIdx) {
          step.setAttribute('data-state', 'done');
          if (dot) dot.textContent = '✓';
        } else if (idx === activeIdx) {
          step.setAttribute('data-state', 'active');
          if (dot) dot.textContent = String(idx + 1);
        } else {
          step.setAttribute('data-state', 'pending');
          if (dot) dot.textContent = String(idx + 1);
        }
      });
      conduits.forEach((conduit, idx) => {
        if (idx < activeIdx) conduit.setAttribute('data-done', 'true');
        else conduit.removeAttribute('data-done');
      });
    }

    setText(LABELS.starting);
    updateStepper('starting');

    let navigating = false;
    async function poll() {
      if (navigating) return;
      try {
        const res = await fetch('/status', { cache: 'no-store' });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        if (data.phase === 'ready' && data.url) {
          navigating = true;
          setText(LABELS.ready);
          updateStepper('ready');
          richStage.setAttribute('data-ready', 'true');
          const reduced = document.documentElement.dataset.motion === 'reduced' ||
            (document.documentElement.dataset.motion === 'system' &&
              window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
          setTimeout(() => window.location.replace(data.url), reduced ? 40 : 280);
          return;
        }
        if (data.phase === 'error') {
          const msg = data.message || (zh ? '启动失败' : 'Failed to start Studio');
          statusEl.dataset.error = 'true';
          richStatusEl.dataset.error = 'true';
          richStage.setAttribute('data-error', 'true');
          setText(msg);
          trackEl.hidden = true;
          richTrackEl.hidden = true;
          if (data.log_path) {
            const logMsg = (zh ? '日志文件：' : 'Log: ') + data.log_path;
            logEl.hidden = false;
            logEl.textContent = logMsg;
            richLogEl.hidden = false;
            richLogEl.textContent = logMsg;
          }
          return;
        }
        setText(LABELS[data.phase] || LABELS.starting);
        updateStepper(data.phase || 'starting');
      } catch {
        // Keep polling briefly while the launcher initializes.
      }
      setTimeout(poll, 220);
    }
    poll();
  </script>
</body>
</html>
"""


def _render_splash_html(motion_preference: str = "system") -> str:
    motion = motion_preference if motion_preference in studio_settings.VALID_MOTION_PREFERENCES else "system"
    return _SPLASH_TEMPLATE.replace("__MOTION__", motion, 1)


def default_install_root() -> Path:
    return Path(__file__).resolve().parents[2]


def studio_log_path(credentials_path: Path | None = None) -> Path:
    return default_credentials_path(credentials_path).parent / "studio.log"


def resolve_python_executable(install_root: Path, *, windowed: bool) -> Path:
    """Resolve the repo venv Python interpreter, preferring pythonw.exe for silent Windows launches."""
    if sys.platform == "win32":
        names = ("pythonw.exe", "python.exe") if windowed else ("python.exe",)
        for name in names:
            candidate = install_root / ".venv" / "Scripts" / name
            if candidate.is_file():
                return candidate
        current = Path(sys.executable)
        if windowed and current.name.lower() == "python.exe":
            sibling = current.with_name("pythonw.exe")
            if sibling.is_file():
                return sibling
        return current
    venv_bin = install_root / ".venv" / "bin" / "python"
    return venv_bin if venv_bin.is_file() else Path(sys.executable)


def _is_port_listening(port: int, host: str = "127.0.0.1") -> bool:
    if (
        sys.platform == "win32" and host == "127.0.0.1"
        and type(port) is int and 0 < port <= 65535
        and hasattr(socket, "SO_EXCLUSIVEADDRUSE") and socket.has_ipv6
    ):
        # An IPv4-only bind can miss a dual-stack wildcard listener on Windows.
        with suppress(OSError):
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                probe.bind(("::", port))
            return False
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except OSError:
        return False


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wait_pid_exit(pid: int, timeout_sec: float = 5.0) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            return
        time.sleep(0.1)


def _stop_existing_studio_on_port(port: int, timeout_sec: float = 4.0) -> None:
    """Terminate an older VibeBaton Studio listener holding ``port`` on Windows."""
    if not _is_port_listening(port):
        return
    if sys.platform != "win32":
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline and _is_port_listening(port):
            time.sleep(0.15)
        return
    ps_script = (
        f"$conns = Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue; "
        "foreach ($c in $conns) { "
        "$p = Get-CimInstance Win32_Process -Filter \"ProcessId = $($c.OwningProcess)\" -ErrorAction SilentlyContinue; "
        "if ($p -and $p.Name -match '^pythonw?\\.exe$' "
        "-and $p.CommandLine -match '\\s-m\\s+vibebaton\\s+ui(?:\\s|$)' "
        f"-and $p.CommandLine -match '\\s--port[= ]+{int(port)}(?:\\s|$)') {{ "
        "Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue } }"
    )
    ps_candidate = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    powershell = str(ps_candidate) if ps_candidate.is_file() else "powershell"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", ps_script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            timeout=5,
        )
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline and _is_port_listening(port):
        time.sleep(0.15)


def _build_env(install_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    src_path = str((install_root / "src").resolve())
    existing = env.get("PYTHONPATH", "")
    parts = [p for p in existing.split(os.pathsep) if p] if existing else []
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys([src_path, *parts]))
    env["PYTHONUTF8"] = "1"
    return env


def _run_web_build(install_root: Path, *, show_console: bool, log_file: Path) -> None:
    web_dir = install_root / "web"
    npm = _which_without_curdir("npm.cmd" if sys.platform == "win32" else "npm", os.environ)
    if not npm:
        raise RuntimeError("Studio needs a fresh frontend build but npm is unavailable.")
    creationflags = 0 if show_console else getattr(subprocess, "CREATE_NO_WINDOW", 0)
    node_modules = web_dir / "node_modules"
    try:
        is_linked_modules = node_modules.is_symlink() or node_modules.resolve() != node_modules
    except OSError:
        is_linked_modules = False
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8") as handle:
        # An update may bring new packages. Through a link, npm would empty the folder of another checkout.
        if not node_modules.exists() or not is_linked_modules and not web_packages_match(web_dir):
            try:
                subprocess.run(
                    [npm, "ci"],
                    cwd=str(web_dir),
                    check=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE if not show_console else None,
                    stderr=subprocess.STDOUT if not show_console else None,
                    creationflags=creationflags,
                    timeout=600,
                )
            except subprocess.TimeoutExpired as exc:
                if exc.stdout:
                    text = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
                    handle.write(text)
                raise RuntimeError(f"Frontend dependency install timed out after 600s. See {log_file}") from exc
        cmd = [npm, "run", "build"]
        if is_linked_modules:
            cmd.extend(["--", "--configLoader", "runner"])
        try:
            res = subprocess.run(
                cmd,
                cwd=str(web_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
                timeout=300,
            )
        except subprocess.TimeoutExpired as exc:
            if exc.stdout:
                text = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
                handle.write(text)
            raise RuntimeError(f"Frontend build timed out after 300s. See {log_file}") from exc
        if res.stdout:
            handle.write(res.stdout)
        if res.returncode != 0:
            raise RuntimeError(f"Frontend build failed (exit {res.returncode}). See {log_file}")


def _wait_for_health(port: int, *, process: subprocess.Popen[Any], expected: str, timeout_sec: float = 30.0) -> None:
    url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"New Studio process {process.pid} exited ({process.returncode}). See the startup log.")
        try:
            with urlopen(url, timeout=1.0) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Unexpected Studio health status: {resp.status}")
                headers = resp.headers
        except HTTPError as exc:
            with exc:
                if exc.code != 401:
                    raise RuntimeError(f"Studio health check failed: HTTP {exc.code}") from exc
                headers = exc.headers
        except (OSError, URLError):
            time.sleep(0.15)
            continue
        if not expected or not headers or headers.get(LAUNCH_HEADER) != expected:
            raise RuntimeError(f"Port {port} returned a different Studio instance or build. Close it and relaunch.")
        if process.poll() is None:
            return
    raise TimeoutError(f"VibeBaton Studio did not become ready on port {port} within {timeout_sec:.0f}s")


def _target_studio_url(port: int, credentials_path: Path | None = None) -> str:
    cred_path = default_credentials_path(credentials_path).resolve()
    remote_auth = web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(cred_path))
    if not remote_auth.is_enabled():
        return f"http://127.0.0.1:{port}/"
    code = web_auth.issue_desktop_code(cred_path)
    return f"http://127.0.0.1:{port}/?desktop={code}"


def _studio_bind_host(credentials_path: Path | None = None) -> str:
    """Bind all IPv4 interfaces when remote access is enabled; otherwise stay loopback-only."""
    try:
        cred_path = default_credentials_path(credentials_path).resolve()
        remote_auth = web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(cred_path))
        if remote_auth.is_enabled():
            return "0.0.0.0"
    except (OSError, ValueError):
        pass
    return "127.0.0.1"


def _spawn_studio_server(
    *,
    install_root: Path,
    repo_path: Path,
    port: int,
    show_console: bool,
    exit_on_disconnect: bool,
    log_file: Path,
    credentials_path: Path | None = None,
    launch_id: str = "",
) -> subprocess.Popen[Any]:
    python_exe = resolve_python_executable(install_root, windowed=not show_console)
    cmd = [
        str(python_exe),
        "-m",
        "vibebaton",
        "ui",
        "--repo",
        str(repo_path),
        "--port",
        str(port),
        "--no-open",
    ]
    if _studio_bind_host(credentials_path) == "0.0.0.0":
        cmd.extend(["--host", "0.0.0.0"])
    if exit_on_disconnect:
        cmd.append("--exit-on-disconnect")
    env = _build_env(install_root)
    if launch_id:
        env[LAUNCH_ENV] = launch_id
        # Ignore pre-checkout bytecode without deleting shared caches or changing other Python jobs.
        cmd[1:1] = ["-P", "-B", "-X", f"pycache_prefix={log_file.parent / os.urandom(16).hex()}"]
    if show_console and sys.platform == "win32":
        return subprocess.Popen(
            cmd,
            cwd=str(install_root),
            env=env,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
    return _spawn_logged(cmd, install_root, env, log_file)


def _spawn_logged(cmd: list[str], root: Path, env: dict[str, str], log_file: Path) -> subprocess.Popen[Any]:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handle = log_file.open("a", encoding="utf-8")
    kwargs: dict[str, Any] = {
        "cwd": str(root),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": handle,
        "stderr": subprocess.STDOUT,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(cmd, **kwargs)
    finally:
        with suppress(OSError):
            handle.close()


def spawn_restart_launcher(
    *,
    repo_path: Path,
    port: int,
    wait_pid: int,
    credentials_path: Path | None = None,
    exit_on_disconnect: bool = True,
    install_root: Path | None = None,
) -> None:
    """Spawn a detached launcher helper that waits for the current server to stop, rebuilds if needed, and starts anew."""
    root = install_root or default_install_root()
    cred = default_credentials_path(credentials_path)
    show_console = studio_settings.load_show_console_on_launch(cred)
    python_exe = resolve_python_executable(root, windowed=not show_console)
    cmd = [
        str(python_exe),
        "-m",
        "vibebaton.studio_launcher",
        "--restart",
        "--wait-pid",
        str(wait_pid),
        "--repo",
        str(repo_path),
        "--port",
        str(port),
        "--no-open",
    ]
    if not exit_on_disconnect:
        cmd.append("--no-exit-on-disconnect")
    if show_console:
        cmd.append("--console")
    log_file = studio_log_path(cred)
    _spawn_logged(cmd, root, _build_env(root), log_file)


class _SplashState:
    def __init__(self, log_path: Path, motion_preference: str = "system") -> None:
        self._lock = threading.Lock()
        self.phase = "starting"
        self.message = ""
        self.url = ""
        self.log_path = str(log_path)
        self.motion_preference = (
            motion_preference if motion_preference in studio_settings.VALID_MOTION_PREFERENCES else "system"
        )

    def set(self, phase: str, *, message: str = "", url: str = "") -> None:
        with self._lock:
            self.phase = phase
            self.message = message
            self.url = url

    def snapshot(self) -> dict[str, str]:
        with self._lock:
            return {
                "phase": self.phase,
                "message": self.message,
                "url": self.url,
                "log_path": self.log_path,
                "motion_preference": self.motion_preference,
            }


class _SplashHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, state: _SplashState) -> None:
        self.splash_state = state

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/status"):
                    payload = json.dumps(self.server.splash_state.snapshot()).encode("utf-8")  # type: ignore[attr-defined]
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                snap = self.server.splash_state.snapshot()  # type: ignore[attr-defined]
                body = _render_splash_html(snap.get("motion_preference", "system")).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/"


def launch_studio(
    *,
    repo_path: Path,
    port: int = 7860,
    install_root: Path | None = None,
    credentials_path: Path | None = None,
    browser_only: bool = False,
    no_open: bool = False,
    wait_pid: int = 0,
    force_console: bool = False,
    exit_on_disconnect: bool = True,
    stop_existing: Callable[[int], None] = _stop_existing_studio_on_port,
    build_runner: Callable[[Path, bool, Path], None] | None = None,
    server_spawner: Callable[..., subprocess.Popen[Any]] | None = None,
    health_waiter: Callable[..., None] | None = None,
    window_opener: Callable[..., str] = launch_studio_window,
) -> int:
    """Start VibeBaton Studio with an immediate splash window and background startup."""
    root = (install_root or default_install_root()).resolve()
    repo = repo_path.resolve()
    cred = default_credentials_path(credentials_path).resolve()
    show_console = bool(force_console or studio_settings.load_show_console_on_launch(cred))
    motion_pref = studio_settings.load_motion_preference(cred)
    if motion_pref == "system" and system_animates():
        motion_pref = "full"
    log_file = studio_log_path(cred)

    splash_state = _SplashState(log_file, motion_preference=motion_pref)
    splash_server: _SplashHTTPServer | None = None
    splash_thread: threading.Thread | None = None
    icon_guard = None

    if not no_open:
        splash_server = _SplashHTTPServer(splash_state)
        splash_thread = threading.Thread(target=splash_server.serve_forever, name="studio-splash", daemon=True)
        splash_thread.start()
        mode = window_opener(splash_server.url, app_mode=not browser_only)
        if mode == "app":
            with suppress(Exception):
                from .windows_icon import start_windows_taskbar_icon_guard

                icon_guard = start_windows_taskbar_icon_guard()

    try:
        if wait_pid > 0:
            splash_state.set("stopping_old")
            _wait_pid_exit(wait_pid)
        if needs_web_build(root):
            splash_state.set("building_web")
            inputs = web_inputs(root)
            if build_runner is not None:
                build_runner(root, show_console, log_file)
            else:
                _run_web_build(root, show_console=show_console, log_file=log_file)
            record_web_build(root, inputs)

        splash_state.set("checking")
        snapshot = runtime_snapshot(root)
        launch_id = os.urandom(24).hex()
        expected = startup_proof(launch_id, repo, cred, snapshot)
        splash_state.set("stopping_old")
        stop_existing(port)
        if _is_port_listening(port):
            raise RuntimeError(f"Port {port} is still occupied. Close the other service before opening Studio.")
        splash_state.set("starting_server")
        process = (server_spawner or _spawn_studio_server)(
            install_root=root, repo_path=repo, port=port, show_console=show_console,
            exit_on_disconnect=exit_on_disconnect, log_file=log_file, credentials_path=cred, launch_id=launch_id,
        )
        try:
            (health_waiter or _wait_for_health)(port, process=process, expected=expected)
        except BaseException:
            if process is not None and process.poll() is None:
                with suppress(OSError):
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        with suppress(subprocess.TimeoutExpired):
                            process.wait(timeout=2)
            raise

        target_url = _target_studio_url(port, cred)
        splash_state.set("ready", url=target_url)
        if splash_server is not None:
            time.sleep(1.5)
        return 0
    except Exception as exc:
        splash_state.set("error", message=str(exc))
        with suppress(OSError):
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as handle:
                handle.write(f"[launcher error] {exc}\n")
        if splash_server is not None:
            time.sleep(8.0)
        return 1
    finally:
        if icon_guard is not None:
            with suppress(Exception):
                icon_guard.stop()
        if splash_server is not None:
            with suppress(Exception):
                splash_server.shutdown()
                splash_server.server_close()
        if splash_thread is not None:
            splash_thread.join(timeout=1.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Silent launcher for VibeBaton Studio")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--wait-pid", type=int, default=0)
    parser.add_argument("--console", action="store_true")
    parser.add_argument("--no-exit-on-disconnect", action="store_true")
    args = parser.parse_args(argv)
    # The desktop shortcut always names a folder; the project chosen in Settings replaces it. A restart keeps the open one.
    chosen = None if args.restart else studio_storage.load_default_workspace(default_credentials_path())
    return launch_studio(
        repo_path=chosen or Path(args.repo),
        port=args.port,
        browser_only=args.browser,
        no_open=args.no_open or args.restart,
        wait_pid=args.wait_pid,
        force_console=args.console,
        exit_on_disconnect=not args.no_exit_on_disconnect,
    )


if __name__ == "__main__":
    raise SystemExit(main())
