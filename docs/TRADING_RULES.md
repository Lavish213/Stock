# Trading rules

What the bot does with the creator's posts, and the rules it adds on top.
The principle: **follow her calls and her own trade management; add only
rules that limit damage when she, the parser or the market is wrong.**

Everything here runs the same way in paper and live mode. Live trading still
needs its own approval (`docs/REAL_MONEY_READINESS.md`). Every number is an
environment variable, so it can be changed without a code change. Note that
changing code or `requirements-deploy.txt` invalidates a paper or live
approval; changing `.env` values does not.

Where these rules came from: 103 of her real posts (Instagram screenshots in
`data/ocr_cache`), replayed with `scripts/replay_ocr_cache.py`. Her own words
on trade management: *"you should always sell 85% and ride the rest out
unless it reaches the stop loss"*, *"all I did was aim for 20% ... sold 80%
of them once they were up 20%"*, *"cheap trades aren't meant to be held for
long"*.

## 1. Entries

| Her post | What the bot does |
|---|---|
| Complete option alert: ticker, CALL/PUT, strike, expiry | Enters, after every gate in §4 |
| Conditional: "if it breaks and holds above X, the Y calls" (or "reclaim A–B and hold above") **with** a complete contract | **Arms** the setup and waits; see §2 |
| Any complete contract with a price level ("over $235 I like the $240 calls", "AMD loses $475, $470 puts") | Treated as conditional: arms and waits. Never bought immediately. A level that contradicts the contract, two levels, or an unexplained price near the strike is refused. |
| Company names (Tesla, Google, Intel) | Read as their tickers (`lavish_core/trading/creator_language.py`) |
| Conditional without a contract or a single clear level | Held for review. No trade. |
| Recap, teaser ("link in bio"), flow/whale note, macro note | Ignored |
| Negated or hedged ("don't", "maybe", "watch only", "cancelled", a question) | Ignored |
| Perps or leveraged tokens | Ignored, and the operator is alerted |

## 2. Conditional setups (`lavish_core/trading/armed_setups.py`)

- Armed only if the direction matches the contract: calls need "above",
  puts need "below". A contradiction is refused, and the operator is alerted.
- **Hold rule:** `CONDITIONAL_HOLD_MINUTES` (5) consecutive *closed*
  1-minute candles beyond her level, all closing **after** she posted. A wick
  through the level doesn't count, and neither does a move that happened
  before the post.
- **No chasing:** the entry's price-drift check is measured from her level.
  If price is more than `MAX_PRICE_DRIFT_SINCE_ALERT_PCT` (3%) past it, the
  bot skips. The candle gatekeeper is skipped, because the hold rule replaces it.
- **Lifetime:** until the close of the session it was armed for (the next
  session if posted after hours). A post that says "tomorrow" while the
  market is open is refused rather than armed for today.
- A newer setup for the same contract replaces the older one. Each setup
  fires at most once.
- You get an operator alert for each step: armed, confirmed and entering,
  or expired.
- Switch: `CONDITIONAL_SETUPS_ENABLED` (true).

## 3. Exits (`lavish_core/trade/options_exit_monitor.py`)

**Scale-out (her style)**

| Trigger | Action |
|---|---|
| Underlying reaches **her target** | Sell `OPTIONS_SCALE_OUT_FRACTION` (80%) of contracts; the rest is a runner |
| No target given, premium **+20%** (`OPTIONS_SCALE_OUT_GAIN_PCT`) | Same 80% / runner |
| Runner falls back to the entry price | Sell the runner (`runner_breakeven_stop`), so a winner can't turn into a loss |
| One contract only | Scale-out sells it all |

The scale-out is remembered per position, so a restart does not trim
twice. Switch: `OPTIONS_SCALE_OUT_ENABLED` (true).

**Following her exit posts** (`lavish_core/trading/creator_exits.py`)

| Her post | Action |
|---|---|
| "sell 90% and ride the rest", "take 50% profits", "trim half" | Sell that fraction of the matching position |
| "take profits" with no number | Sell 85%, her stated house rule |
| "STC", "close it", "stopped out", "call it a day/week", "trade is closed" | Close the position |
| "target is X **then** we sell 85%", "if it hits X sell" | Ignored: that's a plan, and the scale-out at her target already does it |
| "trade closed green" | Ignored: describes the day's price, not an exit |

- The post must name the ticker of an **option** position the bot holds. If
  it names none of them, or several, nothing is sold, and the operator is
  alerted when the bot holds option positions.
- Equity sells continue on the existing equity path.
- The request is executed by the position's own exit monitor, with the
  same order-safety machinery as every other exit.

**Guardrails that always apply** (unchanged)

| Rule | Default |
|---|---|
| Her stated stop (underlying) | Close everything |
| Premium stop loss | −50% |
| Trailing stop | Armed at +30%; exits after a 20% give-back from the high |
| Expiry day | Forced close 30 min before the bell |
| Max hold | 8 hours, then forced close |

**Exit profiles** (`OPTIONS_EXIT_PROFILE`)

| Setting | `tight` (default) | `patient` |
|---|---|---|
| Max hold | 8 hours | 13 calendar days, counted from the entry even after a restart |
| Premium stop loss | -50% | Off. Her stated stop still closes everything. The most a trade can lose is what it cost. |
| Trailing stop | +30% / 20% | Off |
| Scale-out | 80% at +20% or her target | 50% at +100% or her target |
| Runner stop | Breakeven | Off |

Any single `OPTIONS_*` value set in `.env` overrides the profile, so remove the
old ones to use `patient`. In `patient` mode the monitor does nothing while the
market is closed. Simulations on data not used for tuning (2024 to 2026, and
2006 to 2017) show `patient` pays off only when the direction of her calls is
right about 60 to 70% of the time or more, and about a quarter of trades lose
everything. Neither profile makes money on picks with no edge.

## 4. Account rules (the bot's own; `lavish_core/trade/entry_rules.py` and existing modules)

| Rule | Default | Variable |
|---|---|---|
| Option budget per trade | $200 | `DEFAULT_OPTION_TRADE_DOLLARS` |
| Equity budget per trade | $500 | `DEFAULT_TRADE_DOLLARS` |
| Per-trade dollar cap (from the approval) | approval `max_trade_usd` | `max_trade_notional_usd` risk limit |
| Max open positions (incl. in-flight entries) | 3 | `MAX_OPEN_POSITIONS` |
| Max new entries per trading day | 3 | `MAX_ENTRIES_PER_DAY` |
| No new entries in the last N minutes | 20 | `NO_ENTRY_LAST_MINUTES` |
| No same-day-expiry entries in the last N minutes | 120 | `ZERO_DTE_CUTOFF_MINUTES` |
| Daily / weekly loss stop | 3% / 7% of equity | `DAILY_LOSS_LIMIT_PCT`, `WEEKLY_LOSS_LIMIT_PCT` |
| Consecutive-loss stop | 5 | `MAX_CONSECUTIVE_LOSSES` |
| Max bid/ask spread | 50% | `OPTION_MAX_SPREAD_PCT` |
| Minimum parser confidence | 0.55 | `SIGNAL_CONFIDENCE_FLOOR` |
| Pattern-day-trader guard | under $25k equity: 3 day trades / 5 days | `PDT_*` |

All of these fail closed when the data they need is unavailable, unless
`RISK_CHECK_FAIL_OPEN=true`, which pre-flight refuses in live mode.

## 5. Known limits

- **Alert source:** her Patreon posts reach the bot by email (`docs/EMAIL_RELAY.md`), once you set it up.
- **Her public posts rarely contain a tradeable call.** The details are behind
  the paywall. Until a real alert source is connected, nothing here has
  been exercised on her actual alerts.
- **Equity positions** don't scale out or follow her trim posts; that stays manual.
- **Crash during a partial sale:** a restart that finds the trim order still
  open treats the quantity mismatch as unverified. It halts new entries
  (kill switch) for operator review rather than guessing.
- **The account caps aren't atomic.** Two alerts arriving in the same
  instant can exceed a count by one. The dollar caps (`reserve_entry`) are
  atomic.
- **Simulators don't model everything.** The replay harnesses in
  `lavish_core/validation/` don't model the account caps or the scale-out
  runner. Dedicated tests cover them instead.
- **None of this is evidence of profitability.** That needs the paper run and
  a strategy evaluation.
