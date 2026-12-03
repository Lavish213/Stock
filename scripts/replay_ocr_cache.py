"""Offline replay of cached creator-post OCR text through the real alert router.

Feeds every cached OCR result (data/ocr_cache/<image>.json or .txt) to
alert_handler.handle_alert_text and records what the router decided:
WOULD TRADE (the parsed signal it would have handed to the trade handler),
HELD (classified as progress/macro/conditional/flow/position management),
or SKIPPED (with the router's last log line as the reason).

Safe by construction: TRADE_MODE is forced to dry, execute_trade_from_post is
replaced by a recorder, operator alerts are dropped, and any HTTP call from
`requests` raises. Nothing reaches a broker, Discord or the network.

    python scripts/replay_ocr_cache.py --out /tmp/replay.json
    python scripts/replay_ocr_cache.py --cache path/to/ocr_cache --source patreon

Use it to check routing changes against real creator posts before deploying,
and to measure how many posts the bot could act on at all. It says nothing
about whether those trades would have made money.
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HELD_KINDS = ("progress_update", "macro_context", "conditional_setup", "flow_context", "position_management")


def _no_network(*_a, **_k):
    raise AssertionError("network call attempted during offline replay")


def _exit_probe(text, rec):
    from lavish_core.trading.creator_exits import exit_fraction
    fraction = exit_fraction(text)
    if fraction is not None:
        rec["exit"] = fraction
    return fraction is not None


def _read_text(cache: Path, stem: str) -> str:
    j, t = cache / f"{stem}.json", cache / f"{stem}.txt"
    if j.exists():
        return json.loads(j.read_text()).get("text", "")
    return t.read_text()


def replay(cache: Path, source: str) -> list[dict]:
    os.environ["TRADE_MODE"] = "dry"
    os.environ.pop("RESEARCH_CONTEXT_DB", None)
    sys.path.insert(0, str(ROOT))
    import requests
    import lavish_core.trading.alert_handler as ah
    from lavish_core.vision.extract_signal import parse_text

    rows = []
    stems = sorted({p.stem for p in cache.iterdir() if p.suffix in (".json", ".txt")})
    for stem in stems:
        text = _read_text(cache, stem)
        rec = {"kinds": [], "logs": [], "signal": None, "exit": None, "armed": None}
        original_classify = ah.classify

        def classify(s, rec=rec):
            out = original_classify(s)
            rec["kinds"].append(out.get("kind"))
            return out

        class Capture(logging.Handler):
            def emit(self, record, rec=rec):
                rec["logs"].append(record.getMessage())

        handler = Capture()
        ah.log.addHandler(handler)
        try:
            with patch.object(requests, "post", _no_network), patch.object(requests, "get", _no_network), \
                 patch.object(requests, "request", _no_network), \
                 patch.object(ah, "classify", classify), \
                 patch.object(ah, "post_discord", lambda *a, **k: None), \
                 patch.object(ah, "_route_exit", lambda t, src, rec=rec: _exit_probe(t, rec)), \
                 patch.object(ah, "_arm_conditional",
                              lambda instr, tags, parsed, *a, rec=rec: rec.__setitem__("armed", (tags, parsed))), \
                 patch.object(ah, "execute_trade_from_post", lambda sig, rec=rec: rec.__setitem__("signal", sig)), \
                 patch.object(ah, "parse_alert",
                              lambda text="", img_path=None, source="", _t=text: dict(parse_text(_t, source=source),
                                                                                       image=str(img_path))):
                ah.handle_alert_text("", image_path=f"/virtual/{stem}.jpg", source=source)
        except Exception as exc:  # record, keep going
            rec["logs"].append(f"EXCEPTION {type(exc).__name__}: {exc}")
        finally:
            ah.log.removeHandler(handler)

        if rec["exit"] is not None:
            outcome = "WOULD EXIT"
            detail = f"sell {rec['exit']:.0%} of the matching held position"
        elif rec["armed"] is not None:
            tags, parsed = rec["armed"]
            cond = tags.get("condition") or {}
            complete = all(parsed.get(k) for k in ("ticker", "side", "strike", "expiry")) and cond.get("level")
            outcome = "WOULD ARM" if complete else "HELD: conditional (no contract or no level)"
            detail = (f"{parsed.get('ticker')} {parsed.get('side')} {parsed.get('strike')} {parsed.get('expiry')} "
                      f"when {cond.get('direction')} {cond.get('level')}")
        elif rec["signal"]:
            s = rec["signal"]
            outcome = "WOULD TRADE"
            detail = " ".join(str(x) for x in (s.get("action"), s.get("ticker") or s.get("symbol"), s.get("side"),
                                               s.get("strike"), s.get("expiry")) if x)
        else:
            held = [k for k in rec["kinds"] if k in HELD_KINDS]
            if held:
                outcome = "HELD: " + held[-1]
            elif rec["logs"]:
                outcome = "SKIPPED: " + rec["logs"][-1][:90]
            else:
                outcome = "SKIPPED: no actionable instruction"
            p = parse_text(text)
            detail = f"ticker={p.get('ticker')} side={p.get('side')} strike={p.get('strike')} exp={p.get('expiry')}"
        rows.append({"image": stem, "outcome": outcome, "detail": detail, "excerpt": " ".join(text.split())[:220]})
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cache", type=Path, default=ROOT / "data" / "ocr_cache")
    ap.add_argument("--source", default="patreon")
    ap.add_argument("--out", type=Path, help="write per-post results as JSON")
    args = ap.parse_args(argv)
    if not args.cache.is_dir():
        print(f"No OCR cache at {args.cache}", file=sys.stderr)
        return 2
    rows = replay(args.cache, args.source)
    if args.out:
        args.out.write_text(json.dumps(rows, indent=1))
    buckets = collections.Counter(r["outcome"] if r["outcome"].startswith(("HELD", "WOULD")) else "SKIPPED"
                                  for r in rows)
    print(f"posts: {len(rows)}")
    for k, n in buckets.most_common():
        print(f"{n:5d}  {k}")
    for r in rows:
        if r["outcome"] == "WOULD TRADE":
            print(f"  would trade: {r['image']}  {r['detail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
