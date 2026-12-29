# Alert tracker

Answers one question: would copying her have made money at the prices you could really get?

For every option alert it logs the price she posted, the real bid and ask when the bot saw it, and the bid after 1 hour, at the end of that day, after 5 days, at her sell post, and at expiry. Buying is counted at the ask, selling at the bid, with fees. It places no orders.

**Use it**

1. Set up one alert source and Alpaca paper keys (needed for option quotes).
2. Start `run_ingest.py`. It works with `TRADE_MODE=dry`, with the paper gate closed, and with `EMAIL_RELAY_EXECUTE=false`.
3. Read `data/alert_tracker_report.txt`, or run `python -m lavish_core.reporting.alert_tracker`. It also posts to Discord on Fridays.

It gives no verdict until 100 alerts have finished (`ALERT_TRACKER_MIN_ALERTS`). In simulations, 50 alerts caught a real +10% edge only 8% of the time, 100 caught it 18%, 200 caught it 44% and 400 caught it 77%. "No clear edge yet" often just means not enough alerts.

**Trades in her comments**

Emails that say "See comments" hold no trade. Copy the comment and paste it in:

```
python -m lavish_core.trading.post_check --track
```

Paste, press Enter, then Ctrl-D. It prints what the bot would do and logs the trade for the tracker. Leave out `--track` to only look. It never places an order. The price is taken when `run_ingest.py` next reads it, so paste soon after she posts. Posts older than 12 hours are skipped.

The report also shows whale posts and her own trades separately.

**Limits**

- Alerts seen while the market is closed are priced at the next open.
- Setups that wait for a price level are tracked only if they trigger. In email review mode they are tracked and never bought.
- On Alpaca's free plan option quotes are indicative, not the exact market quote.
- `Followed her` covers alerts that expired or that she closed. If she never posts an exit, it uses the last bid before expiry.

**Price limit**

`MAX_PREMIUM_OVER_POSTED_PCT=0.05` skips a trade when the option already costs more than 5% above her posted price. It only applies when the post states a price, and not to setups that waited for a level.

**Skip rules (off by default)**

`SKIP_RULES=all` skips new option buys that did worst in a study of 944 alerts from other traders in 2023. Or pick some, like `SKIP_RULES=friday,cheap`. Restart the bot after a change.

- `friday`: any Friday entry
- `late_day`: entries from 2 pm New York time
- `cheap`: contracts priced under $0.50

They never block a sell. Alerts far above her posted price are already covered by the 5% price limit. The tracker report shows results with and without these rules, even while they are off.
