---
name: expat-rent-bot-ops
description: >-
  Operational, security, product, and growth runbook for @expat_rent_bot (EuroRent AI / ExpatRent).
  Use this skill whenever maintaining, debugging, auditing, deploying, monitoring, or promoting
  the Telegram bot in this repository.
---

# ExpatRent Bot (`@expat_rent_bot`) — Operations, Security & Growth Skill

## 1. Architecture & Live Environment

- **Bot:** `@expat_rent_bot` (ID `8603905857`), community group `ExpatRent Community` (`@ExpatRent_Community`, `-1004303604754`).
- **Repository:** `Kuper-666/euro_rent_bot`, branch `main` (auto-deploys to Render).
- **Production URL:** `https://euro-rent-bot.onrender.com` (webhook mode: `/webhook`, health endpoint: `/health`, landing: `/`, B2B: `/b2b`, SEO: `/robots.txt`, `/sitemap.xml`).
- **Database:** Supabase (`Users`, `UserChecks`, `PostedListings`, etc.). Migrations live in `migrate_*.sql` and must be applied in Supabase SQL Editor.
- **Background jobs:** 14 jobs registered in `scheduler.py` (`register_jobs`), including hourly scanners/reminders, 6h Reddit monitor & reactivation, daily group digests & admin report (23:00 Berlin), and 5m proactive `check_bot_health`.
- **External monitoring:** `py monitor_check.py` (read-only; never prints secrets) and Antigravity automation **Daily ExpatRent Bot Monitor** (`expat-rent-bot-monitor`, scheduled daily at `21:00 UTC`).

## 2. Security Rules (Mandatory)

1. **Never expose `TELEGRAM_TOKEN` in URLs, `/health`, logs, or chat output.**
   - Webhook endpoint is `/webhook` (see commit `9dba115`), verified via `X-Telegram-Bot-Api-Secret-Token` (`get_webhook_secret()` in `health.py`).
   - `/health` must never return `actual_url` or `expected_url`.
   - Always check `token_leaked_in_response == false` via `monitor_check.py`.
2. **Never commit `.env` or print secret values.** Inspect only key names and lengths.
3. **Token rotation runbook** (after any suspected leak):
   - Revoke token in `@BotFather` (`/revoke`).
   - Update `TELEGRAM_TOKEN` in Render env vars and local `.env`.
   - Set/rotate `WEBHOOK_SECRET_TOKEN` in Render if desired.
   - Verify via `py monitor_check.py`.

## 3. Verification & Health Runbook

1. **Live check (read-only):**
   ```powershell
   py C:\Users\Radik\Desktop\rent_bot\monitor_check.py
   ```
   Confirm: `alerts: []`, `bot.ok: true`, `webhook.pending_update_count < 10`, `webhook.last_error_message: null`, `health.status_code: 200`, `health.token_leaked_in_response: false`, `supabase` readable.
2. **Full test suite (before pushing changes):**
   ```powershell
   py -m pytest test_bot.py test_smart_poster.py test_bot_handlers.py test_lifecycle.py test_source_tracking.py -q
   ```
3. **Telegram menu commands (`setMyCommands`):**
   Keep default (RU) and `language_code="en"` synced with the 13 core commands: `start`, `balance`, `pay`, `pdf`, `vip`, `cities`, `trend`, `holygrail`, `favorites`, `profile`, `ref`, `lang`, `help`.
4. **Database migrations check:** Verify columns in `Users` (`source`, `first_check_at`, `first_check_reminder_at`, `last_reactivation_at`, `reminders_opt_out`) and table `UserChecks` exist after schema updates.

## 4. Known Gotchas & Coding Rules

- **`bot.py` uses CRLF (`\r\n`)** line endings — preserve them when patching.
- **Event loop safety:** Wrap all synchronous/blocking calls (Supabase, Groq, `pytesseract`/OCR, PDF generation, URL fetching) with `asyncio.to_thread(...)`.
- **Pricing consistency:** Actual bot pricing (`handlers/payments.py`) is:
  - `300 Stars (~3€)` = **3 checks** (`/pay_3`)
  - `900 Stars (~9€)` = **10 checks** (`/pay_9`)
  - `1900 Stars (~19€)` = **Unlimited / month** (`/pay_19`)
  Keep `templates/home.html`, `messages.py`, reminders, and promo copy synced with these exact numbers.
- **Referral triggers (`handlers/listing_analyzer.py`):** Aha-moment (`free_used == 1`) and 5-check trigger (`free_used % 5 == 0`) must stay **outside** the `referred_by` branch so organic users also receive them. Always use `https://t.me/share/url?url=...&text=...` for 1-tap Telegram sharing.
- **Group handler (`handlers/groups.py`):** Always define `has_url` before branching on `is_group_admin`, and match URLs anywhere in the message (`re.search`), not only at position 0.
- **Ephemeral Render disk:** `metrics_events.jsonl` and `referral_events.jsonl` reset on every Render redeploy; rely on Supabase (`Users` + `UserChecks`) for durable analytics.

## 5. Growth, Attribution & Promotion Workflow

1. **Always tag promotion links with `?start=<source>`** (lowercase `[a-z0-9_-]{1,64}`), handled by `source_tracking.py`:
   - Landing page: `?start=landing`
   - Community group: `?start=group`
   - Reddit: `?start=reddit_berlin`, `?start=reddit_germany`, `?start=reddit_expats`
   - Telegram chats/channels: `?start=tg_<channel_slug>`
   - Referral links: `?start=ref_<code>` (auto-attributed as `referral`)
   - Shared analyses: `?start=an_<token>` (auto-attributed as `share`)
2. **Measure every channel weekly** via admin commands `/sources` (7d & 30d launch → check conversion %), `/stats` (lifecycle funnel stages), and `/users`.
3. **Prioritize highest-converting channels:** double down on sources with highest launch-to-first-check conversion; see [GROWTH_PLAYBOOK.md](../../../docs/GROWTH_PLAYBOOK.md) for copy templates and weekly cadence.
