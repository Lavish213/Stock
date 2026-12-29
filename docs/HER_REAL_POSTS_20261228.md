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
