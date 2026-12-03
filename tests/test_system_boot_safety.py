# Pre-flight refuses broker-attached configurations that would hide failures
# or weaken risk checks. Dry mode (what CI runs) must be unaffected.
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _boot(tmp_path, **env):
    base = {k: v for k, v in os.environ.items()
            if k not in ("LIVE_TRADE", "RISK_CHECK_FAIL_OPEN", "DISCORD_WEBHOOK_URL", "TRADE_MODE", "ALPACA_BASE_URL")}
    base.update(ALPACA_API_KEY="dummy", ALPACA_SECRET_KEY="dummy", PATREON_ACCESS_TOKEN="dummy",
                LAVISH_PAPER_READINESS_FILE=str(tmp_path / "none.json"))
    base.update(env)
    r = subprocess.run([sys.executable, str(ROOT / "system_boot.py")], cwd=ROOT, env=base,
                       capture_output=True, text=True, timeout=120)
    return r.stdout


@pytest.mark.parametrize("env,line", [
    (dict(TRADE_MODE="dry", LIVE_TRADE="false"), "[FAIL] LIVE_TRADE is set"),
    (dict(TRADE_MODE="paper", DISCORD_WEBHOOK_URL=""), "[FAIL] DISCORD_WEBHOOK_URL is missing"),
    (dict(TRADE_MODE="live", ALPACA_BASE_URL="https://api.alpaca.markets", DISCORD_WEBHOOK_URL="https://x",
          RISK_CHECK_FAIL_OPEN="true"), "[FAIL] RISK_CHECK_FAIL_OPEN=true is not allowed in live"),
    (dict(TRADE_MODE="paper", DISCORD_WEBHOOK_URL="https://x", RISK_CHECK_FAIL_OPEN="true"),
     "[warn] RISK_CHECK_FAIL_OPEN=true"),
    (dict(TRADE_MODE="paper", DISCORD_WEBHOOK_URL="https://x"), "NEW ENTRIES HALTED"),
])
def test_preflight_flags_unsafe_settings(tmp_path, env, line):
    assert line in _boot(tmp_path, **env)


def test_dry_mode_without_webhook_has_no_new_failures(tmp_path):
    out = _boot(tmp_path, TRADE_MODE="dry", DISCORD_WEBHOOK_URL="")
    assert "DISCORD_WEBHOOK_URL" not in out and "LIVE_TRADE" not in out
