# Her Patreon, studied end to end

Covers every Patreon email in the owner's inbox from June 24, 2025 to December 28, 2026. No post text is copied here.

## What was in the emails

| When | What the email held |
|---|---|
| June to mid August 2025 | Titles only. Trades were paid extras, mixed with sports bets and gossip |
| Mid August to November 2025 | The trade was in a picture |
| December 2025 to early January 2026 | Full trades. 16 contracts |
| February to July 2026 | Monthly digests only. The owner was not a member |
| Late August 2026 on | "See comments", newsletters, and setups that wait for a price |

She has said members are moving to her own site and app.

## Did her picks beat random days?

27 dated calls with a known contract or direction: 11 from 2025 screenshots and the 16 above. Each was compared with 20,000 random draws of other days in the same stock, within 60 trading days.

| Bought at that day's close | Her calls | Random days | Chance luck does this well |
|---|---|---|---|
| Stock, next day | +0.7% | +0.2% | 23% |
| Stock, after 5 days | +1.0% | +0.9% | 45% |
| Stock, after 10 days | +2.4% | +1.7% | 37% |
| Option, next day (estimate) | +4% | -6% | 17% |
| Option, held to expiry (estimate) | +11% | +95% | 58% |

No edge is proven. The held-to-expiry averages swing on one or two big winners, and the middle result is -100%.

**Correction.** An earlier estimate put the 16 contracts at +37% the next day. It assumed a fill halfway between that day's open and close. Her stocks rose 1.6% on average between open and close on the day she posted. With a fill at the close, the same 16 come out at +9%, with a range of -26% to +45%.

## Whale posts and her own trades

Of the 16 contracts, 11 were labeled as whale trades and 5 were hers. Sold the next day after a fill at the close, whale posts averaged +40% (7 of 11 won) and her own averaged -61% (0 of 5). She closed one of the 5 the same day at a profit, which daily prices can't show. This is far too few trades to act on. The tracker now reports the two groups separately.

By default the bot buys her own trades and only tracks whale trades. Of the 16 it would have bought three, all SPY.

## Older titles

30 post titles from June to October 2025 name a stock but usually not a direction. If all were calls, the stock was 1.8% lower on average a day later. Some may have been puts, so this is not evidence against her.

## How many trades would settle it

Next-day results swing by about 100 points per trade. Seeing a real +10% edge 80% of the time takes about 650 trades. A +20% edge takes about 160.

## Limits

- Option results are estimates from daily stock prices, not real quotes.
- Only trades the owner had access to are included.
- Several comparisons were run, so one good-looking number is expected by luck.
- Her comments since August 2026 have not been seen.

## Ideas taken from similar projects

- Check a creator's posts before trading them: `python -m lavish_core.trading.post_check`. The idea comes from Auto-Trader's `parse` command.
- Score each kind of post separately, as copytrade-bot does with its tags.
- Not built: reading Discord or app notifications from the computer. It would matter if her new app sends full trades in notifications.
