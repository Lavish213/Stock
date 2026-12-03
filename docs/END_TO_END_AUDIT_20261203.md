# End-to-end audit — 2026-12-03

Scope: the whole path from a creator post to a closed position, plus the
operator controls around it. Branch `claude/focused-ramanujan-obf2dt`.
Method: source reading, the existing test suites, new regression tests, and an
offline replay of 103 real cached creator posts through the production router.
No broker, Patreon or Discord was contacted, and no order (paper or live) was
placed. Live trading is **not** authorised by anything in this document.

Companion documents: `docs/PHASE0_BROKER_BASELINE_20261113.md` (broker-path
inventory, P0-1..P0-6) and `docs/PAPER_QUALIFICATION_RUNBOOK.md` (how to
produce the paper approval).

## Bottom line

The execution and safety plumbing is in reasonable shape after this round.
The bot is **not** ready to trade, for three reasons:

1. **It cannot hear the creator yet.** No authenticated source is configured
   (Patreon API access is pending).
2. **It would act on almost none of her posts.** Replaying 103 real cached
   posts through the router, **0** would trade. 22 are held as conditional,
   flow, position or macro context. The other 81 are skipped: 30 paywall
   teasers, 43 recaps or commentary, and the rest lack a ticker or direction
   or have conflicting fields. That includes the one complete-looking alert
   (HOOD), which was correctly rejected. Her main style is conditional ("over X
   I like the 1/16 calls"). Since 2026-12-03 those arm and wait for the level to
   hold (`docs/TRADING_RULES.md`), but her public teasers never include the contract.
3. **No paper evidence exists**, so the paper gate keeps new entries halted.
   That is by design.

## 1. Fixed on this branch (with regression tests)

| ID | Gap | Fix | Tests |
|---|---|---|---|
| P0-1..P0-4 | Flatten no-op, ungated side doors, two mode switches, silent startup failure | See the Phase 0 doc, section 5 | see that doc |
| E1 | Month-name expiry dropped an explicit year ("Jan 16, 2027" became the next Jan 16) | Parser honours the year | `tests/test_extract_signal.py` |
| A1 | Option submit timeout or 5xx followed by a lookup miss was marked `rejected`: reservation released and the alert retried. The order may exist (lookups lag), and the retry gets a new minute-bucketed client id, risking a **duplicate position**. | A 4xx (`BrokerOrderRejected`) is a definitive rejection and can be retried. Anything else is held as `submission_unknown` with the reservation kept and the operator alerted. | `tests/test_trade_handler_options_budget.py` |
| A2 | A held `submission_unknown` entry blocked that symbol forever | Reconcile releases an Alpaca **entry** that the broker still doesn't know after `UNKNOWN_SUBMISSION_GRACE_SECONDS` (600). It never touches exits, orders with a broker id or orders with fills, and adopts a late-appearing order. Tradier can't prove absence, so it stays held. | `tests/test_unknown_submission_resolution.py` |
| A3 | Approval `max_trade_usd` (dollars) was written into `max_pos_per_symbol` (a share/contract **count**): a $250 cap allowed 250 contracts. No per-trade dollar cap existed in paper. | New `max_trade_notional_usd` risk limit, enforced atomically in `reserve_entry` for equity and options. Paper writes it (tighten-only). Live also applies the live approval's cap. | `tests/test_trade_notional_cap.py`, `validation_tests/test_paper_readiness.py` |
| A3b | The paper gate compared an unset budget as $0 while the handler sized it at $500 equity / $200 options | Gate uses the same defaults as the handler | `tests/test_trade_notional_cap.py` |
| A4 | After cancelling a partial-fill remainder, journal and monitor used the **pre-cancel** fill count, so contracts that filled during the cancel had no exit monitor | Re-poll after cancel. Use the final cumulative fill. Quarantine if the count goes backwards or is inconsistent. | `tests/test_options_entry_partial_fill.py` |
| A5 | Pre-flight accepted settings that hide failures | `system_boot.py`: FAIL on any `LIVE_TRADE`; FAIL in paper/live without `DISCORD_WEBHOOK_URL`; FAIL in live with `RISK_CHECK_FAIL_OPEN=true` (WARN in paper); WARN when the paper approval file is missing (entries will start halted). Dry and CI unaffected. | `tests/test_system_boot_safety.py` |
| A6 / P0-6 | Empty `infra/Dockerfile`, compose and system-requirements files; unpinned `requirements.txt` looked deployable | Placeholders removed. `requirements.txt` header says it is not the deploy set. | — |
| A8 | No repeatable way to check routing against real creator posts | `scripts/replay_ocr_cache.py`: offline, dry, network calls raise. Outside the runtime digest, so it doesn't invalidate approvals. | manual run: 103 posts, 0 trade |

## 2. Needs you (cannot be done without your input or access)

| # | Item | Why it blocks | What to provide or decide |
|---|---|---|---|
| U1 | **Alert source access** | Nothing to trade without it | Patreon API creator access (`campaigns.posts` scope). Note: the Patreon API only returns posts for a campaign you **own**; as a patron you'll likely need the signed alert feed or a different route. Decide which. **Built (2026-12-03):** the email relay reads her Patreon notification emails (`docs/EMAIL_RELAY.md`); it needs your Gmail app password and a `--check` run to confirm the emails contain the full post. |
| U2 | ~~Conditional-entry policy~~ **Done (2026-12-03)** | You delegated the rules | Conditional setups now arm and wait for a 5-minute hold beyond her level. See `docs/TRADING_RULES.md` §2. |
| U3 | ~~Trim / close orchestration~~ **Done (2026-12-03)** | You delegated the rules | Scale-out like hers (80% at her target or +20%, runner at breakeven), and her own trim/close posts are followed. See `docs/TRADING_RULES.md` §3. |
| U4 | **Risk caps** (defaults now set) | The approval file still needs your dollar caps | The bot's own defaults are in `docs/TRADING_RULES.md` §4 (3 open positions, 3 entries/day, $200 options). The approval's `max_trade_usd`, `max_gross_exposure` and `max_daily_loss_usd` are still yours to write. |
| U5 | **Server and deployment observations** | `deployment_recovery` and `notifications` evidence must be observed on the real host | Run the paper runbook, steps 1–6 |
| U6 | **Strategy evaluation** (live only) | No evidence the strategy is profitable; the replay measures routing, not P&L | Acceptance criteria fixed in advance, plus broker exports |
| U7 | **Key rotation** (live only) | Required live evidence | Rotate keys and record it |
| U8 | **Forensic reports 00–38** | Never received; this audit stands alone | Send the zip if you want them cross-checked |
| U9 | **Remove `LIVE_TRADE`** from the server `.env` | Bot now refuses to start with it | One-line edit |

## 3. Needs a live environment (can only be verified on the server or with a paper account)

- Real Alpaca **options** order lifecycle: partial fills, cancel races, the 403/422 bodies the 4xx classification relies on, and expiry and exercise handling.
- That the Alpaca order-by-client-id lookup really returns 404 (not 200 with an empty body) for unknown ids. A2 depends on this.
- Discord webhook delivery and rate limits under a burst of alerts.
- Restart, kill -9, network drop and reboot recovery (runbook, `deployment_recovery`).
- OCR on the server's tesseract build (26 local tests are skipped for lack of the binary; CI installs it).

## 4. Open engineering items (could be built, but deliberately not done unasked)

| # | Item | Risk | Why not done now |
|---|---|---|---|
| O1 | Isolated execution gateway (one process owns broker keys; everything else sends intents) | Defence in depth: side doors are quarantined in code but still share env keys | Architectural change; needs a decision |
| O2 | Kill switch also blocks **buy-to-cover** of short options or equity | Low: the bot doesn't open shorts on this path | Behaviour change to an emergency control. Confirm intended semantics first. |
| O3 | Minute-bucketed default `client_order_id` (P0-5) | Low: the production handler passes explicit ids | Only affects callers that omit ids |
| O4 | ~~Conditional-entry engine and creator-exit following~~ | Done | See U2/U3 |
| O5 | Tradier parity for A2 (absence proof) | Tradier entries stay held until manual review | Tradier isn't the configured broker |
| O6 | `requirements.txt` pins | Research env drift only | Not on the deploy path |

## 5. Test results for this round

- `tests/`: **338 passed**.
- `validation_tests/`: 3323 passed, 26 failed. All 26 are OCR tests that need the `tesseract` binary, which this container lacks. They are the same 26 as the baseline, and CI runs them with tesseract installed.
