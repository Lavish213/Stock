# system_boot.py
# Pre-flight check run by start_bot.sh before launching run_ingest.py.
#
# This used to check imports/paths for lavish_core.vision.king_master,
# lavish_core.trade.alpaca_handler, and lavish_core.trading.auto_signal_runner -
# none of which are the real live pipeline (that's run_ingest.py, which
# itself doesn't even use alpaca_handler.py or auto_signal_runner.py -
# start_bot.sh's own comment already flags auto_signal_runner.py as
# orphaned). A pre-flight check that validates the wrong modules is worse
# than no check at all - it either prints false failures for things that
# don't matter, or false confidence ("all imports OK!") while missing a
# real problem in the modules that actually run. Rewritten to check what
# actually matters for a real deployment, and to exit non-zero on a real
# problem so start_bot.sh can abort instead of launching into a broken run.
from __future__ import annotations
import importlib
import os
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv

print("Running pre-flight check...\n")
ok = True

# 1. .env - anchored to this script's own directory (see run_ingest.py's
# identical comment), not load_dotenv()'s cwd-dependent default.
_env_path = Path(__file__).resolve().parent / ".env"
if _env_path.exists():
    before = set(os.environ)
    load_dotenv(_env_path)
    loaded = len(set(os.environ) - before)
    print(f"[ok] .env found at {_env_path} ({loaded} new key(s) loaded from it).")
else:
    print(f"[warn] No .env at {_env_path} - relying on whatever's already in the shell environment.")

# 2. Required credentials actually present (not just "the var exists with an empty default")
broker_provider = os.getenv("BROKER_PROVIDER", "alpaca").strip().lower()
if broker_provider == "tradier":
    required = {"TRADIER_API_KEY": os.getenv("TRADIER_API_KEY")}
else:
    required = {
        "ALPACA_API_KEY": os.getenv("ALPACA_API_KEY"),
        "ALPACA_SECRET_KEY": os.getenv("ALPACA_SECRET_KEY"),
    }
has_patreon_static = bool(os.getenv("PATREON_ACCESS_TOKEN"))
has_patreon_refresh = all(os.getenv(k) for k in ("PATREON_CLIENT_ID", "PATREON_CLIENT_SECRET", "PATREON_REFRESH_TOKEN"))

for name, val in required.items():
    if val:
        print(f"[ok] {name} is set.")
    else:
        print(f"[FAIL] {name} is missing - copy env.example to .env and fill it in.")
        ok = False

has_discord=bool(os.getenv("DISCORD_USER_TOKEN") and os.getenv("DISCORD_INGEST_ACCEPT_TOS_RISK")=="1")
if has_discord:
    def configured_ids(name):
        values=[value.strip() for value in os.getenv(name,'').split(',') if value.strip()]
        return bool(values) and all(value.isdigit() and int(value)>0 for value in values)
    if not configured_ids('DISCORD_WATCH_CHANNEL_IDS') or not (
            configured_ids('DISCORD_WATCH_AUTHOR_IDS') or configured_ids('DISCORD_WATCH_WEBHOOK_IDS')):
        print('[FAIL] Discord requires watched channel IDs and trusted creator or webhook IDs.')
        ok=False
    try:
        from importlib.metadata import version, PackageNotFoundError
        version('discord.py-self')
        try:
            version('discord.py')
        except PackageNotFoundError:
            pass
        else:
            raise RuntimeError('Conflicting Discord packages')
        import discord
        if hasattr(discord,'Intents'):
            raise RuntimeError('Incorrect Discord library API')
        age=int(os.getenv('DISCORD_MAX_ALERT_AGE_SECONDS','120'))
        if not 1<=age<=900:
            raise ValueError('Discord freshness window invalid')
    except (ImportError,PackageNotFoundError,ValueError,RuntimeError):
        print('[FAIL] Discord listener package/configuration invalid; use discord.py-self only and an age of 1 to 900 seconds.')
        ok=False
has_private_feed=False
try:
    from lavish_core.feeds import alert_feed
    if alert_feed.enabled():
        alert_feed.settings()
        has_private_feed=True
except (ValueError,TypeError):
    print("[FAIL] Private feed configuration invalid; check paper mode, loopback host, port and strong secret.")
    ok=False
has_email_relay=False
try:
    from lavish_core.feeds import email_relay
    if email_relay.enabled():
        email_relay.settings()
        has_email_relay=True
except (ValueError,TypeError):
    print("[FAIL] Email relay configuration invalid; see docs/EMAIL_RELAY.md (user, app password, folder, creator).")
    ok=False
if has_patreon_static or has_patreon_refresh or has_discord or has_private_feed or has_email_relay:
    print("[ok] At least one authenticated-source configuration is present (connectivity is checked separately).")
else:
    print("[FAIL] No alert source configured: configure Patreon, the email relay, a permitted Discord listener, or the private signed feed.")
    ok=False

trade_mode = os.getenv("TRADE_MODE", "dry").lower()
if trade_mode not in ("dry", "paper", "live"):
    print(f"[FAIL] TRADE_MODE={trade_mode!r} is not dry/paper/live.")
    ok = False
else:
    print(f"[ok] TRADE_MODE={trade_mode}"
          + (" - will submit REAL orders with real money." if trade_mode == "live" else ""))

# 2b. Settings that are dangerous with a broker attached. These only matter
# in paper/live; dry runs (CI, local) are unaffected.
if os.getenv("LIVE_TRADE") is not None:
    # trade_agent.resolve_trade_mode() refuses to run with it; fail here
    # instead of at the first flatten/emergency command.
    print("[FAIL] LIVE_TRADE is set - it has been removed; delete it and use TRADE_MODE only.")
    ok = False
if trade_mode in ("paper", "live"):
    if os.getenv("DISCORD_WEBHOOK_URL", "").strip():
        print("[ok] DISCORD_WEBHOOK_URL is set (operator alerts).")
    else:
        # Without it every kill-switch, reconciliation and flatten alert is
        # only printed to the journal, where nobody is watching.
        print(f"[FAIL] DISCORD_WEBHOOK_URL is missing - required in {trade_mode} mode so halts and failures reach you.")
        ok = False
    if os.getenv("RISK_CHECK_FAIL_OPEN", "false").strip().lower() in ("1", "true", "yes", "on"):
        if trade_mode == "live":
            print("[FAIL] RISK_CHECK_FAIL_OPEN=true is not allowed in live mode (risk/market checks would pass when they error).")
            ok = False
        else:
            print("[warn] RISK_CHECK_FAIL_OPEN=true - risk and market-hours checks pass when they error. Not valid for qualification evidence.")
if trade_mode == "paper":
    readiness = Path(os.getenv("LAVISH_PAPER_READINESS_FILE")
                     or Path(__file__).resolve().parent / "data" / "paper-readiness.json")
    if readiness.exists():
        print(f"[ok] Paper approval file present at {readiness} (validated by the bot at startup).")
    else:
        print(f"[warn] No paper approval at {readiness} - the bot will start with NEW ENTRIES HALTED "
              "(exits still run). See docs/PAPER_QUALIFICATION_RUNBOOK.md.")
try:
    from lavish_core.utils.safety import check_trading_endpoint
    default = "https://sandbox.tradier.com/v1" if broker_provider == "tradier" else "https://paper-api.alpaca.markets"
    key = "TRADIER_BASE_URL" if broker_provider == "tradier" else "ALPACA_BASE_URL"
    check_trading_endpoint(trade_mode, os.getenv(key, default), broker_provider)
    print("[ok] Broker endpoint matches trading mode.")
except ValueError as exc:
    print(f"[FAIL] {exc}")
    ok = False

# 3. The real live modules actually import cleanly
modules = [
    "run_ingest",
    "lavish_core.patreon.patreon_trigger",
    "lavish_core.discord_ingest.listener",
    "lavish_core.trading.alert_handler",
    "lavish_core.trading.trade_handler",
    "lavish_core.trade.broker",
    "lavish_core.trade.candle_gatekeeper",
    "lavish_core.trade.circuit_breaker",
    "lavish_core.trade.reconcile",
    "lavish_core.feeds.alert_feed",
    "lavish_core.vision.extract_signal",
    "lavish_core.db.hybrid_store",
]
for module in modules:
    try:
        importlib.import_module(module)
        print(f"[ok] import {module}")
    except Exception as e:
        print(f"[FAIL] import {module}: {e}")
        ok = False

# 4. tesseract the system BINARY, not just the pytesseract python package -
# a very common real-deployment gap (pip install succeeds, OCR silently
# fails at runtime because the actual `tesseract` executable isn't on PATH)
if shutil.which("tesseract"):
    print("[ok] tesseract binary found on PATH.")
else:
    print("[FAIL] tesseract binary not found - apt install tesseract-ocr (or your distro's equivalent). "
          "pip installing pytesseract alone is not enough, it's a wrapper around this binary.")
    ok = False

print()
if ok:
    print("Pre-flight check passed - ready for launch.")
    sys.exit(0)
else:
    print("Pre-flight check FAILED - fix the [FAIL] items above before starting the bot.")
    sys.exit(1)
