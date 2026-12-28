# What's left

Updated December 28, 2026. Work top to bottom. Each phase says who does it and when it is finished.

## Phase 1: Clean up GitHub (you, about 20 minutes)

- [ ] Merge PR #48 once its checks are green. It already contains PR #47, so close #47 after.
- [ ] Merge `claude/alert-tracker` after #48.
- [ ] Make the Stock repo private.
- [ ] Replace the Google API key found in the old history of Lavish-stock and CRAVE.
- [ ] Archive Lavish-stock. It is an old copy of CRAVE.
- [ ] Delete old `codex/` branches that are already merged.

Done when: one main branch, private repo, old key dead.

## Phase 2: Get her alerts in (you, about 30 minutes)

This decides whether the project can work at all.

- [ ] Turn on Patreon email notifications for her new posts.
- [ ] Turn on Gmail 2-step verification and make an app password.
- [ ] Turn on IMAP and make a Gmail filter with the label `lavish-alerts`.
- [ ] Fill in the `EMAIL_RELAY_` lines in `.env`. Keep `EMAIL_RELAY_EXECUTE=false`.
- [ ] Run `python -m lavish_core.feeds.email_relay --check 5 --env-file .env`.
- [ ] Confirm the emails show the full trade: ticker, strike, expiry.
- [ ] If they are cut off, pick another route. The signed alert feed is already built (`docs/SIGNED_ALERT_FEED.md`).
- [ ] Collect 20 or more of her real paid alerts to test the reader against.

Done when: 5 of 5 emails read correctly.

## Phase 3: Put it on a server (you, with help, about 1 to 2 hours)

- [ ] Rent a small Ubuntu server ($5 to $6 a month per `DEPLOY.md`).
- [ ] Install Python, git and tesseract.
- [ ] Clone the repo and install `requirements-deploy.txt`.
- [ ] Make a new `.env` from `env.example`. Remove any `LIVE_TRADE` line.
- [ ] Add Alpaca paper keys from a flat paper account with options turned on.
- [ ] Add a Discord webhook so the bot can reach you.
- [ ] Decide on `PDT_EQUITY_THRESHOLD`. Alpaca dropped the day trade rule. 0 turns the bot's limit off.
- [ ] Run `python3 system_boot.py` until it passes.
- [ ] Install the service and check that it survives a reboot.

Done when: it runs for 3 days without you touching it.

## Phase 4: Watch only (the bot, about 4 to 8 weeks, no money)

- [ ] Start in `TRADE_MODE=dry` with the alert tracker on.
- [ ] Check the Friday report each week.
- [ ] Fix any alert it misreads, and add that alert as a test.
- [ ] Reach 50 finished alerts.
- [ ] Write down your pass mark before looking at the result.

Done when: the tracker gives a verdict. If she loses money at real prices, stop here.

## Phase 5: Code still missing (Claude or Codex)

Needed before paper trading:

- [ ] Rerun the simulations on real single-stock option prices from Alpaca (needs paper keys).
- [ ] Test the reader on her real paid alerts.
- [ ] Track setups that wait for a price level while in email review mode.
- [ ] Backup stop held at the broker in case the bot dies. Confirm Alpaca supports it for options first.
- [ ] Find the cause of the old duplicate-order glitch in the synthetic replay, or show it is gone (`docs/BOT_EVIDENCE_RUBRIC_20261016.md`, R4).
- [ ] Fix the four broken test tools: `fake_creator`, `production_alert_replay` (makes no trades from the command line), `wsb_smallcap_month` (crashes) and `options_risk_comparison` (timed out at 170 seconds).

Useful, not blocking:

- [ ] Long-dated trades (more than 45 days) are ignored on purpose. Decide if you want them.
- [ ] Phrases it still skips, like "take 20% and run" and "hedge into the close".
- [ ] Read edits and replies to her posts.
- [ ] Share positions do not scale out or follow her trim posts.
- [ ] Posts about moving a stop, rolling a trade or averaging down are not followed.
- [ ] Kill switch also blocks buying back a short. Decide if that is right.
- [ ] One process should own the broker keys (gap O1 in `docs/END_TO_END_AUDIT_20261203.md`).

Cleanup:

- [ ] Delete dead code: `core/`, `agents/`, `lavish_ui/`, `archive/`, the old dashboard and the unused ML gate.
- [ ] Delete about 30 empty Python files.
- [ ] Pin or remove `requirements.txt`. Only `requirements-deploy.txt` is used.

## Phase 6: Decisions only you can make

- [ ] Exit style: `tight` (default, 50% stop) or `patient` (up to 13 days, no premium stop).
- [ ] Most money per trade, total money at risk, and most you can lose in a day.
- [ ] What result counts as good enough to go on.
- [ ] Whether to trade her puts and her cheap out-of-the-money trades. Both did badly in testing.

## Phase 7: Paper trading (4 weeks or more, fake money)

Follow `docs/PAPER_QUALIFICATION_RUNBOOK.md`.

- [ ] Freeze the code. Any change restarts this phase.
- [ ] Run the two read-only checks.
- [ ] Run one full paper order cycle and the cash check.
- [ ] Collect the six proof files: alert delivery, cash, order lifecycle, server recovery, notifications, option expiry.
- [ ] Practice failures: kill the process, cut the network, reboot, partial fill, cancel.
- [ ] Practice the emergency stop and sell-everything.
- [ ] Write the approval file with your limits. It lasts 7 days at most, so renew it weekly.
- [ ] Set the trade budgets, start the service, and turn the halt off by hand.
- [ ] Compare paper results with the tracker every week.

Done when: 4 weeks with no mismatched orders and results above your pass mark.

## Phase 8: Real money (only if phases 4 and 7 both pass)

- [ ] Replace every key that was ever exposed, and limit permissions.
- [ ] Get the strategy results checked from broker exports, not the bot's own numbers.
- [ ] Set up a separate live account with only money you can lose.
- [ ] Write the separate live approval file (`docs/REAL_MONEY_READINESS.md`).
- [ ] Start at the smallest size, one trade at a time.
- [ ] Set a stop rule in advance: the loss that turns it off for good.
- [ ] Ask a tax pro how frequent option trades are taxed.
