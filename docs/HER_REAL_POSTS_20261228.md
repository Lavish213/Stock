# What her real posts look like

From the Patreon emails in the owner's inbox, August 2025 to December 28, 2026. No post text is copied here.

- **December 2025 and January 2026:** emails carried full trades. 16 contracts with ticker, strike and expiry.
- **Before December 2025, and some in January 2026:** the trade was in a picture. The email text was empty or only a comment.
- **Since late August 2026:** the email says "See comments". The trade is in the post's comments, so the email relay cannot copy it.
- Some setups go only to higher tiers (Pro, Private, Elite).
- On December 15, 2026 she said members will move to her own website and app.

`lavish_core/trading/trade_cards.py` reads her format. Before it, the bot read 2 of 16 real contracts. Now it reads 15 of 16. The last one has the year typed as 2036 and is left alone.

- A trade with no side stated is read as a call. She said she posts only calls unless she says put.
- Her own trades can be bought. Trades she labels as a whale's are tracked only, unless `CREATOR_WHALE_TRADES=buy`.
- Expiries over 45 days away and posts with two trades are tracked only.
- This applies only to Patreon sources.

## Reading rules added later the same day

- **Waiting trades:** a card with one entry trigger ("Entry trigger: $885", "break and hold above", "5 minute candle closes above") waits for that price and is never bought right away. The bot confirms with 5 one-minute closes in a row, which is stricter than one 5 minute candle.
- **Called off:** "SNDK SET UP INVALIDATED" stops the waiting SNDK setup. If the post goes on to a new setup, that one is read. It never sells a position by itself.
- **Can't read it safely:** the bot does nothing and sends a message with the post.
- **Finished, skipped or closed trades** never open a new one.
- **Sells:** checked on 19 of her real lines. General advice ("you should always sell 85%") no longer sells.

- **"Tomorrow" trades** are tracked, not bought today.

Scores: 15 of 16 real contracts, 19 of 19 real sell lines, 15 of 15 setups written in her style, and 20,000 random variations with 0 wrong actions, 89% handled right and 11% left alone. The setups and variations are made up from her format. Her comments since August 2026 have not been seen.
