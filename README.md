# Moon Studio — YouTube Release Bot

An automated release announcer for an AI film & music studio. It monitors one or more YouTube channels (no YouTube API key required), detects whether each drop is a full video, Short, Premiere, or Livestream, optionally writes a crisp AI promo caption, and posts rich cards to **Discord**, **Telegram**, or both.

Runs **100% free and serverless** on GitHub Actions every 15 minutes (plus manual trigger), with a static **Status & Live Card Preview Dashboard** ready for GitHub Pages (`docs/index.html`).

---

## Features

- **Zero external dependencies** — pure Python standard library (no `pip install`, instant startup).
- **No YouTube API key / quota** — reads public Atom RSS feeds and auto-resolves `@handles` or URLs into `UC...` channel IDs.
- **Dual destination** — posts to **Discord** (rich color-coded embeds) and/or **Telegram** (photo card with inline Watch buttons), whichever credentials are configured.
- **Multi-channel config** — manage any number of studio channels in [`channels.json`](channels.json), including per-channel categories, accent colors, destinations, and optional role mentions.
- **Smart release detection** — tags uploads as `New Release`, `Short`, `Premiere`, or `Live Stream` with formatted duration.
- **Optional AI hype caption** — drops in a short studio-style promo blurb when `GEMINI_API_KEY` or `OPENAI_API_KEY` is set; gracefully falls back to a cleaned YouTube description otherwise.
- **Safe delivery guarantees** — seeds existing uploads on first run (never spams old videos), tracks delivery per destination so transient failures retry only the failed platform without double-posting, and backs off on HTTP `429` / `5xx`.
- **Static Status & Preview UI** — open [`docs/index.html`](docs/index.html) directly or publish via GitHub Pages to inspect tracked channels, recent releases, and live Discord & Telegram card previews.

## Architecture

```mermaid
flowchart LR
    YT["YouTube Channels\n(RSS + @handle resolver)"] --> BOT["bot/main.py\n(GitHub Actions cron)"]
    BOT --> ENRICH["Classify & Enrich\n(Video / Short / Premiere)"]
    ENRICH --> CAP["bot/captions.py\n(Gemini / OpenAI / Fallback)"]
    CAP --> DC["Discord Webhook\n(Rich Embed)"]
    CAP --> TG["Telegram Bot API\n(Photo + Buttons)"]
    BOT --> STATE["data/state.json\n(Seen IDs & Retry State)"]
    BOT --> UI["docs/status.json\n(GitHub Pages Dashboard)"]
```

---

## Quickstart (Local)

Requires **Python 3.10+**.

```bash
# 1. Validate config and run unit tests
python -m bot.main --validate-config
python -m unittest discover -s tests -v

# 2. Dry-run preview against live YouTube RSS feeds (posts nothing)
python -m bot.main --dry-run --write-status

# 3. Inspect the dashboard (double-click docs/index.html or serve locally)
python -m http.server 8000 --directory docs
```

To test **real posting** locally:

```bash
cp .env.example .env
# Fill in DISCORD_WEBHOOK_URL and/or TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
python -m bot.main --send-latest
```

### Useful CLI flags

| Flag | Purpose |
| :--- | :--- |
| `--dry-run` | Print Discord & Telegram previews without posting or mutating `data/state.json` |
| `--write-status` | Export `docs/status.json` and `docs/status-data.js` during a dry run |
| `--send-latest` | Force-post the single newest upload per enabled channel (great for demos) |
| `--seed-only` | Mark current feed uploads as seen without posting |
| `--resolve-handles --save-ids` | Resolve `@handles` in `channels.json` and save their `UC...` IDs |
| `--channel "Omeleto"` | Run for one matching channel only |
| `--skip-enrich` | Skip watch-page duration/Shorts probe for faster checks |

---

## Setup Destinations

### Discord Webhook (30 sec)
1. In Discord: **Channel Settings → Integrations → Webhooks → New Webhook**.
2. Copy the webhook URL and set it as `DISCORD_WEBHOOK_URL`.
3. *(Optional)* Set `DISCORD_MENTION` (e.g. `@here` or `<@&ROLE_ID>`).

### Telegram Bot (60 sec)
1. Message `@BotFather` → `/newbot` → copy the token → set `TELEGRAM_BOT_TOKEN`.
2. Add your bot as an **Administrator** of your target Telegram channel.
3. Set `TELEGRAM_CHAT_ID` to `@your_channel_username` (or the numeric `-100...` chat ID).

### Optional AI Captions
Set **either** `GEMINI_API_KEY` (defaults to `gemini-2.5-flash`) **or** `OPENAI_API_KEY` (defaults to `gpt-4o-mini`). No extra packages needed — leave blank to use cleaned YouTube descriptions.

---

## Free Hosting on GitHub Actions + GitHub Pages

1. Push this repo to GitHub (public).
2. Go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `DISCORD_WEBHOOK_URL` *(optional)*
   - `DISCORD_MENTION` *(optional)*
   - `TELEGRAM_BOT_TOKEN` *(optional)*
   - `TELEGRAM_CHAT_ID` *(optional)*
   - `GEMINI_API_KEY` or `OPENAI_API_KEY` *(optional)*
3. Go to **Actions → Release Bot → Run workflow**:
   - Run once with `dry_run = true` to verify feeds.
   - Run once with `send_latest = true` to fire your live demo announcement!
   - After that, the cron schedule (`*/15 * * * *`) checks automatically and commits state updates back to `data/state.json` and `docs/status.json`.
4. *(Optional Status Page)* Go to **Settings → Pages → Build and deployment**, select **Deploy from a branch**, pick `main` / `/docs`, and save.

---

## Assignment Write-up (Ready to Submit)

> **How did you build it, and what would you add next?**
> I built a zero-dependency Python Release Bot that monitors multiple YouTube channels via public Atom RSS feeds (no API quota), classifies uploads as full videos, Shorts, Premieres, or Livestreams, and posts rich formatted cards to both Discord and Telegram with optional Gemini/OpenAI promo captions. It tracks per-destination delivery state in `data/state.json` so it seeds old videos safely on first run and retries only failed platforms without double-posting, hosted for free on GitHub Actions with a static GitHub Pages status & live card preview dashboard (`docs/index.html`). Next, I'd add WebSub/PubSubHubbub push notifications for instant sub-10-second alerts, automatic release-page link injection, and a Slack/X cross-post adapter.
>
> **Tools used:** Python (stdlib), GitHub Actions, GitHub Pages, YouTube Atom RSS, Discord Webhooks, Telegram Bot API, optional Gemini/OpenAI API.

---

## Project Layout

```text
.
├── .github/workflows/release-bot.yml   # Tests + 15-min scheduled bot + manual dispatch
├── bot/
│   ├── config.py                       # channels.json + .env / env var loader
│   ├── youtube.py                      # @handle resolver, RSS parser, Shorts/Premiere enricher
│   ├── captions.py                     # Optional Gemini/OpenAI blurb generator + fallback
│   ├── notifiers.py                    # Discord embed & Telegram photo card senders w/ retries
│   ├── state.py                        # Atomic state.json + public dashboard snapshot export
│   └── main.py                         # CLI entrypoint & orchestration
├── data/state.json                     # Tracked seen IDs and post history
├── docs/                               # Static GitHub Pages status & live card preview UI
├── tests/test_bot.py                   # Offline stdlib unit tests
├── channels.json                       # Studio channel list & settings
└── .env.example                        # Local secret template
```
