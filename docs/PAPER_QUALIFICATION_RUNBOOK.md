# Paper qualification runbook

How to get from "deployed" to "the bot may open paper trades on its own".
This is the missing step between `DEPLOY.md` and `docs/REAL_MONEY_READINESS.md`:
`run_ingest.py` calls `lavish_core.trade.paper_readiness.enforce()` at
startup and on every watchdog tick, and without a valid
`data/paper-readiness.json` it turns the kill switch **on** and keeps it on.
Exits keep working; new entries do not.

Everything here is **paper only**. Nothing in this runbook authorises live
trading, and none of it is evidence that the strategy makes money.

The JSON templates below were checked against the real validator
(`live_readiness.validate_approval`) on 2026-12-03 with placeholder values:
the template passes, and it is rejected for a different account, for
`mode=live`, and for any evidence file edited after its hash was recorded.

---

## 0. Before you start

1. **Merge the safety fixes** (branch `claude/focused-ramanujan-obf2dt`).
   Do this first: the approval is bound to a hash of the code, so *any* code
   change after you collect evidence invalidates all of it.
2. Deploy per `DEPLOY.md` sections 1–6 on the real server. Do **not** start
   the service yet.
3. In the server `.env`:
   - `TRADE_MODE=paper`, `ALPACA_BASE_URL=https://paper-api.alpaca.markets`,
     paper `ALPACA_API_KEY` / `ALPACA_SECRET_KEY`.
   - **No `LIVE_TRADE` line** (the bot now refuses to start with one).
   - At least one authenticated alert source: Patreon (`PATREON_CAMPAIGN_ID`
     + token or client id/secret/refresh token), the signed alert feed
     (`docs/SIGNED_ALERT_FEED.md`), or Discord (read the ToS warning in
     `lavish_core/discord_ingest/listener.py` first).
   - `DISCORD_WEBHOOK_URL` for alerts to you.
   - `DEFAULT_TRADE_DOLLARS=0` and `DEFAULT_OPTION_TRADE_DOLLARS=0` for now.
4. Use **one dedicated paper account** for everything below. Every
   `authenticated-paper` evidence file and the approval must carry the same
   account hash, and it must be the account the bot will trade. Start it
   flat, with no open orders, with options trading enabled.
5. Pick your risk caps now, before seeing any results:
   `max_trade_usd`, `max_gross_exposure`, `max_daily_loss_usd`.

## 1. Freeze the code and record its fingerprints

On the server, from the bot directory, with the venv active and `.env` loaded:

```bash
python -c "from lavish_core.trade.live_readiness import runtime_digest; print(runtime_digest())"
```

```bash
python -c "from dotenv import load_dotenv; load_dotenv(); from lavish_core.trade.live_readiness import source_config_digest; print(source_config_digest())"
```

Save both values. If the second prints `None`, no alert source is
configured correctly — fix that first. From here on, do not `git pull`,
edit code, or change alert-source settings; if you do, restart at step 1.

## 2. Read-only checks (no orders)

```bash
python -m lavish_core.validation.paper_probe --output /private/evidence/raw/paper-connectivity.json
```

Gives `account_id_hash` — the value every paper evidence file must carry.

During market hours:

```bash
python -m lavish_core.validation.paper_market_preflight --env-file /private/alpaca.env --db /opt/lavish-bot/data/brain.db --halt-entries --output /private/evidence/raw/market-preflight.json
```

Both must report `"passed": true`.

## 3. One real paper order cycle

Market open, account flat. Pick a tradable standard option contract expiring
after today and a premium cap you accept:

```bash
python -m lavish_core.validation.paper_cycle --execute-paper --contract YOUR_OCC_SYMBOL --db /private/cycle-1.duckdb --output /private/evidence/raw/cycle-1.json --max-premium-usd YOUR_CAP --quantity 1
```

This places real **paper** orders: entry, exit, then broker-vs-journal and
cash reconciliation. If it does not pass, read the receipt, do not rerun
blindly, and do not reuse its journal. Then recheck cash independently:

```bash
python -m lavish_core.validation.cash_audit --env-file /private/alpaca.env --receipt /private/evidence/raw/cycle-1.json --db /private/cycle-1.duckdb --output /private/evidence/raw/cycle-1-cash.json
```

## 4. Collect the six required observations

The tools above produce *raw* receipts with their own check names
(`paper_connectivity`, `paper_market_preflight`, `paper_order_cycle`). The
approval needs six evidence files with the exact names below. You write each
one after observing the thing yourself, citing the raw receipts.

| Check | Allowed `source` | What you must actually observe |
|---|---|---|
| `source_delivery` | `authenticated-source` | A real alert from your configured source reached the bot (ingest log + stored signal), parsed correctly. Must include `source_id_hash` from step 1. |
| `cash_reconciliation` | `authenticated-paper` | `cycle-1.json` and `cycle-1-cash.json` both reconciled (cash error ≤ $0.02, no unexplained activity). |
| `authenticated_paper_lifecycle` | `authenticated-paper` | Beyond the one cycle: a partial fill or cancel handled correctly, and a restart mid-position that recovered exit supervision with no broker/ledger drift. |
| `deployment_recovery` | `deployed-observation` | On the server: `systemctl restart`, a killed process (`kill -9`), a network drop, and a host reboot — each time the service came back, reconciliation ran, open positions got a monitor, ledger intact. |
| `notifications` | `deployed-observation` | Discord alerts actually arrived for startup, kill switch on/off, a reconciliation failure and a flatten (`flatten_all.py --confirm --dry-run` does **not** alert; use a real paper flatten). |
| `option_settlement_review` | `operator-review` (or `authenticated-paper`) | You reviewed how the paper account handled an option expiry or exercise: funding, resulting shares, next-day activity. |

`strategy_evaluation` and `key_rotation` are **not** required for paper.
They are required for live.

### Evidence file template

One file per check, e.g. `/opt/lavish-bot/data/evidence/notifications.json`:

```json
{
  "check": "notifications",
  "source": "deployed-observation",
  "synthetic": false,
  "passed": true,
  "observed_at": "2026-12-10T15:42:00+00:00",
  "runtime_sha256": "<runtime_digest from step 1>",
  "summary": "What you saw, when, and which receipts/log lines prove it."
}
```

Additional required fields:
- `source_delivery`: `"source_id_hash": "<source_config_digest from step 1>"`.
- Every `authenticated-paper` file: `"account_id_hash": "<from paper-connectivity.json>"`.

Rules the validator enforces: `observed_at` must be timezone-aware, no more
than 30 days old, and **earlier than the approval's `issued_at`**. Never mark
a simulation or a lab result as `synthetic: false`. Once you hash a file, do
not edit it.

## 5. Write the approval

Hash each evidence file:

```bash
sha256sum /opt/lavish-bot/data/evidence/*.json
```

Then create `/opt/lavish-bot/data/paper-readiness.json` (or point
`LAVISH_PAPER_READINESS_FILE` at another private path). Relative
`evidence_path` values resolve from the approval file's folder.

```json
{
  "schema_version": 1,
  "mode": "paper",
  "operator_approved": true,
  "issued_at": "2026-12-11T14:00:00+00:00",
  "expires_at": "2026-12-18T14:00:00+00:00",
  "runtime_sha256": "<runtime_digest from step 1>",
  "source_id_hash": "<source_config_digest from step 1>",
  "paper_account_id_hash": "<account_id_hash from paper-connectivity.json>",
  "limits": {
    "max_trade_usd": 250,
    "max_gross_exposure": 1000,
    "max_daily_loss_usd": 100
  },
  "checks": {
    "source_delivery":               {"status": "passed", "source": "authenticated-source", "evidence_path": "evidence/source_delivery.json",               "sha256": "<sha256>"},
    "cash_reconciliation":           {"status": "passed", "source": "authenticated-paper",  "evidence_path": "evidence/cash_reconciliation.json",           "sha256": "<sha256>"},
    "authenticated_paper_lifecycle": {"status": "passed", "source": "authenticated-paper",  "evidence_path": "evidence/authenticated_paper_lifecycle.json", "sha256": "<sha256>"},
    "deployment_recovery":           {"status": "passed", "source": "deployed-observation", "evidence_path": "evidence/deployment_recovery.json",           "sha256": "<sha256>"},
    "notifications":                 {"status": "passed", "source": "deployed-observation", "evidence_path": "evidence/notifications.json",                 "sha256": "<sha256>"},
    "option_settlement_review":      {"status": "passed", "source": "operator-review",      "evidence_path": "evidence/option_settlement_review.json",      "sha256": "<sha256>"}
  }
}
```

The limits shown are examples only — use the caps you chose in step 0.
`expires_at` can be at most 7 days after `issued_at`. `chmod 600` the file.

## 6. Verify, then enable entries

Check the approval without starting anything:

```bash
python -c "from dotenv import load_dotenv; load_dotenv(); from lavish_core.trade.broker import get_account; from lavish_core.trade.live_readiness import validate_approval; a=get_account(); print(validate_approval('data/paper-readiness.json', account_id=a['id'], mode='paper'))"
```

It must print `'paper_ready': True, 'reasons': []`. Any reason listed names
exactly what is wrong (e.g. `notifications:evidence_changed`,
`deployment_recovery:different_runtime`).

Then:
1. Set `DEFAULT_TRADE_DOLLARS` / `DEFAULT_OPTION_TRADE_DOLLARS` to values at
   or below `max_trade_usd`.
2. Start the service: `sudo systemctl enable --now lavish-bot`.
3. A valid approval **does not** clear an existing halt. Check, review, then
   clear it yourself:

   ```bash
   python kill_switch.py --status
   ```

   ```bash
   python kill_switch.py --off
   ```

## 7. Keeping it valid

- The approval expires after at most 7 days; evidence after 30. Renewing
  needs fresh `observed_at` values, not just new dates on old files.
- Any code update, `requirements-deploy.txt` change, alert-source change or
  different paper account invalidates the approval; the bot halts entries
  again on its own.
- The gate is re-checked on every watchdog tick (about every 30 s). The moment
  the approval expires or is invalidated, the kill switch goes on. After you
  renew, you must clear it again with `kill_switch.py --off`; renewal alone
  does not resume entries.
- Follow `DEPLOY.md` section 9 daily. Use `kill_switch.py --on` first and
  `flatten_all.py --confirm` (with `TRADE_MODE=paper`) in an emergency.

## What passing this does and does not mean

It means the paper pipeline was observed working end to end on your server,
for your account and this exact code. It does **not** show the strategy is
profitable, and it is not a live-trading approval. Live additionally needs
`strategy_evaluation` (independently verified broker exports against
acceptance criteria you fixed in advance) and `key_rotation`, a separate
live approval file, and your explicit decision.
