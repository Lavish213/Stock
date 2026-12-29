from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import contextlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, List, Optional
from unittest.mock import patch

from lavish_core.db.hybrid_store import DEFAULT_DB

log = logging.getLogger("post_check")

SOURCE = "patreon_paste"
MAX_AGE = timedelta(hours=12)
MAX_CHARS = 8000


def queue_path() -> Path:
    return Path(DEFAULT_DB).with_name("pasted_posts.jsonl")


def _contract(signal: dict) -> str:
    return f"{signal['ticker']} ${float(signal['strike']):g} {str(signal['side']).lower()} expiring {signal['expiry']}"


def _levels(signal: dict) -> str:
    parts = [f"{name} {float(signal[key]):g}" for name, key in (("target", "target_hint"), ("stop", "stop_hint")) if signal.get(key)]
    return f" ({', '.join(parts)})" if parts else ""


def check(text: str) -> List[str]:
    import lavish_core.trading.alert_handler as ah
    from lavish_core.trading.creator_exits import exit_fraction

    said: List[str] = []
    seen: List[str] = []

    def buy(signal):
        what = _contract(signal) if signal.get("strike") else f"{signal.get('symbol')} shares"
        verb = "SELL" if signal.get("action") == "SELL" else "BUY"
        said.append(f"{verb} {what}{_levels(signal)}")

    def wait(signal, condition, *, track_only=False):
        what = " ".join(str(v) for v in (condition or {}).values() if v is not None) if isinstance(condition, dict) else condition
        said.append(f"{'WATCH' if track_only else 'WAIT THEN BUY'} {_contract(signal)}{_levels(signal)} when price does: {what}")

    def wait_plain(_text, tags, parsed, *args, **kwargs):
        if parsed.get("strike") and parsed.get("expiry") and parsed.get("side"):
            wait(parsed, tags.get("condition"))

    def leave(_text, _source):
        fraction = exit_fraction(_text)
        if fraction is None:
            return False
        said.append(f"SELL {fraction:.0%} of the matching option, if you hold it")
        return True

    with contextlib.ExitStack() as stack:
        for name, fake in (("execute_trade_from_post", buy), ("_arm_card", wait), ("_arm_conditional", wait_plain),
                           ("_route_exit", leave), ("post_discord", lambda *a, **k: None),
                           ("_call_off", lambda tickers, source: said.append(f"STOP WAITING on {', '.join(tickers)}"))):
            stack.enter_context(patch.object(ah, name, fake))
        stack.enter_context(patch.object(ah.alert_tracker, "observe", lambda s: seen.append(f"TRACK ONLY {_contract(s)}{_levels(s)}")))
        stack.enter_context(patch.object(ah.alert_tracker, "observe_exit", lambda t: None))
        stack.enter_context(patch.dict(os.environ))
        os.environ.pop("RESEARCH_CONTEXT_DB", None)
        ah.handle_alert_text(text, source=SOURCE)
    return said or seen or ["NOTHING. The bot would leave this post alone"]


def add_to_tracker(text: str, *, now: Optional[datetime] = None) -> None:
    row = json.dumps({"at": (now or datetime.now(timezone.utc)).isoformat(), "text": text[:MAX_CHARS]})
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
        f.write(row + "\n")


def drain(*, handle: Optional[Callable] = None, now: Optional[datetime] = None) -> int:
    path = queue_path()
    working = path.with_suffix(".reading")
    if not working.exists():
        if not path.exists():
            return 0
        os.replace(path, working)
    if handle is None:
        from lavish_core.trading.alert_handler import handle_alert_text as handle
    rows = working.read_text().splitlines()
    working.unlink()
    done = 0
    for line in rows:
        try:
            row = json.loads(line)
            age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(row["at"])
            if age > MAX_AGE:
                log.info("Skipped a pasted post from %s: too old to price", row["at"])
                continue
            handle(row["text"], source=SOURCE, track_only=True)
            done += 1
        except Exception as exc:
            log.warning("Skipped a pasted post (%s)", type(exc).__name__)
    return done


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paste one of her posts or comments and see what the bot would do. Never places an order.")
    parser.add_argument("post", nargs="*", help="the post, or leave empty and paste it, then press Ctrl-D")
    parser.add_argument("--track", action="store_true", help="also log it so the running bot follows its real price")
    args = parser.parse_args(argv)
    text = " ".join(args.post) if args.post else sys.stdin.read()
    if not text.strip():
        print("Nothing pasted.")
        return 1
    logging.disable(logging.CRITICAL)
    try:
        for line in check(text):
            print(line)
    finally:
        logging.disable(logging.NOTSET)
    if args.track:
        add_to_tracker(text)
        print("Saved for the tracker. It gets priced while run_ingest.py is running.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
