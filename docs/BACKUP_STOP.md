# Backup stop at the broker

The bot sells from its own process. If that process dies, nothing watches the position. With this on, one sell stop also rests at Alpaca for each option position.

**Off by default.** Set `OPTIONS_BACKUP_STOP_PCT=0.65` to place it 65% below the entry price. It must be a bigger loss than the bot's own stop (`OPTIONS_OWN_STOP_LOSS_PCT`, 50%). Try it on paper first.

- One stop per position. It covers every contract and shrinks after a partial sale.
- Before the bot sells, it cancels the stop and waits for the broker to confirm.
- After a restart the bot picks up the stop that is already there.
- It asks for a stop that lasts until canceled. If Alpaca refuses, it uses a day order and places a new one each session.
- No stop is placed on contracts too cheap for one (stop price under $0.05), on Tradier, or in dry mode.
- When it triggers it becomes a market order, so the fill can be far below the stop price. It can also trigger on a brief price spike.

**Not proven yet:** Alpaca's docs list stop orders for single options, but this has only run against a simulated broker. Check one on paper: placed, canceled before a sale, filled, and still there after a restart.
