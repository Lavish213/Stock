# Email relay: getting the creator's Patreon posts to the bot

Patreon emails you every time the creator posts. The relay reads those emails
from one Gmail label and feeds them into the same alert pipeline as every
other source, with the same rules (`docs/TRADING_RULES.md`).

Code: `lavish_core/feeds/email_relay.py`. Tests: `tests/test_email_relay.py`.

## Setup (about 10 minutes)

1. **Patreon:** Settings → Email notifications → turn on emails for **new
   posts** from the creator. The bot can only act on what the email contains,
   so if Patreon offers a full-post option, choose it.
2. **Gmail app password:** turn on 2-Step Verification, then go to
   myaccount.google.com → Security → App passwords and create one called
   "lavish". This is a 16-character password that only works for mail
   access and can be revoked on its own. Never use your real password.
3. **Gmail IMAP:** Settings → Forwarding and POP/IMAP → Enable IMAP.
4. **Gmail label and filter:** create a filter with *From* `patreon.com` and
   *Has the words* the creator's name (as it appears in her post emails).
   Set it to **Apply the label** `lavish-alerts`. Don't use "Skip the inbox"
   if you still want to see them yourself; the relay reads without marking
   anything as read.
5. **Server `.env`:**

   ```
   EMAIL_RELAY_ENABLED=true
   EMAIL_RELAY_EXECUTE=false
   EMAIL_RELAY_USER=you@gmail.com
   EMAIL_RELAY_APP_PASSWORD=<the 16-character app password>
   EMAIL_RELAY_FOLDER=lavish-alerts
   EMAIL_RELAY_CREATOR=<her name exactly as in the email's From name or subject>
   ```

6. **Check what the bot sees** (it never trades):

   ```bash
   python -m lavish_core.feeds.email_relay --check 5 --env-file .env
   ```

   For each of the newest 5 emails it prints whether it is readable or why
   not, the text it extracted, how many trade images it found, and whether the
   email looks cut off. Check that:

   - the verdict is `readable`, or `stale_or_future` (that just means old);
   - the text is the **whole** post: ticker, strike, expiry, levels;
   - `truncated` is `False`. If Patreon's emails only include a preview
     ("Read more"), the relay will not trade them, and this route won't work
     for paid posts. Tell me and we'll pick another route.

   If the text is wrong (missing lines, footer junk, cut too early), send
   me the `--check` output with anything private removed, and I'll adjust
   the extraction.

7. **Run in review mode for a few posts.** `system_boot.py` then
   `run_ingest.py`. Each new creator email produces a Discord message
   `📧 [review mode] Creator email received ...` and nothing is traded.
8. **Turn it on:** set `EMAIL_RELAY_EXECUTE=true` and restart. Alerts now go
   through the normal pipeline: parser, conditional arming, her exit posts,
   and every gate in TRADING_RULES §4. The paper gate still applies.

## What it refuses

| Email | Outcome |
|---|---|
| Not from `patreon.com`, or Gmail's DKIM/DMARC check didn't pass | Ignored (forged or forwarded) |
| From another creator | Ignored |
| Sent more than 15 minutes ago (`EMAIL_RELAY_MAX_ALERT_AGE_SECONDS`) | Ignored, never traded late |
| Looks cut off ("Read more", "View full post", ends in "…") | Not traded; you get a Discord warning |
| More than one trade image | Not traded; you get a Discord warning |
| Image that can't be downloaded | Not traded; you get a Discord warning |
| Same email again (label re-applied, duplicate delivery) | Ignored, by Message-ID |
| Emails already in the label when the relay first starts | Skipped; it only acts on new ones |

A crash in the middle of handing an alert to the broker halts new entries
(kill switch) for your review on restart, like the Patreon poller does.

## Notes

- **Only the topmost `Authentication-Results` header counts.** Gmail adds it on
  receipt. A sender can add fake ones lower down, and those are ignored.
  Because of this, **forwarding** from another mailbox doesn't work: use the
  mailbox Patreon actually sends to. A non-Gmail mailbox needs
  `EMAIL_RELAY_IMAP_HOST` and `EMAIL_RELAY_AUTHSERV` set to that provider's
  values.
- **Speed:** the relay keeps the line to the mailbox open (IMAP IDLE), so the
  mail server tells it about new mail right away. If the server can't do that,
  or `EMAIL_RELAY_PUSH=false`, it checks every `EMAIL_RELAY_POLL_SECONDS`.
  What's left is Patreon's own delay in sending the email. Each read logs
  "Creator email read N s after it was sent".
- **Previews:** Patreon sends preview-only emails for text posts unless the
  creator picks "Show full post". Run `--check` on a real email first. If her
  emails are previews, the relay can tell you she posted but can't trade.
  The entry's price-drift check (3%) still protects against a stale fill.
- **Privacy:** the relay never stores or logs the password. The approval
  binding records a hash of the mailbox address, the label and the creator
  name, so changing them requires re-approval. Rotating the app password does
  not.
- **Read-only:** the label is opened read-only. Nothing is marked read, moved
  or deleted.
