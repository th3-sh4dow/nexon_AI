# Hermes Agent on Render Free Tier — for Bicky

Slim deployment of [Hermes Agent](https://github.com/NousResearch/hermes-agent)
(Nous Research, MIT) engineered for Render free: **512MB RAM / 0.1 CPU**,
spin-down after 15 min idle, ephemeral disk, 750 free hrs/month.

## Architecture
- `Dockerfile` — `python:3.14-slim` + `hermes-agent[messaging]` only.
  Official image also ships Node/Chromium/FFmpeg; browser tools need ≥2GB,
  so they are deliberately excluded. Memory env tuning baked in
  (`PYTHONMALLOC=malloc`, `MALLOC_ARENA_MAX=2`, single-thread BLAS, etc.).
- `wrapper.py` — stdlib-only supervisor (~20MB RSS, measured):
  - binds `$PORT`, serves `/health` + `/status` (keep-alive pings = inbound
    traffic, so the service never idle-spins-down);
  - generates Hermes `config.yaml` from env vars (lean toolsets, no browser);
  - restores/syncs Hermes state (`$HERMES_HOME`: memory, skills, sessions,
    cron) to **Google Drive via rclone** — on boot, every 5 min, on SIGTERM;
  - runs `hermes gateway run`, restarts with backoff, never crash-loops the
    web service if the gateway can't start (reason shown on `/status`).
- `render.yaml` — Blueprint, free plan, Singapore region, health check.

## Keep-alive math (within Render rules)
Render's own docs: a free service receiving inbound traffic at least every
15 min never spins down; one service awake 24/7 uses ≤744 of the 750 free
hours/month. Ping `/health` every 10 min from an external cron/uptime
monitor. Do NOT keep a second free service awake in the same workspace.

## One-time steps only Bicky can do
1. **Render account** (free, GitHub sign-in works) + deploy this repo as a
   Blueprint / Docker web service on the **free** plan.
2. **LLM key (free):** Gemini key from https://aistudio.google.com/apikey →
   set `GEMINI_API_KEY` in Render env. (Or OpenRouter free key, or point
   `LLM_PROVIDER=custom` at the Colab Hermes-4 endpoint while it lives.)
3. **Telegram bot (recommended):** @BotFather → `/newbot` → set
   `TELEGRAM_BOT_TOKEN`. This is how you talk to Hermes.
4. **Google Drive persistence:** on any computer with rclone:
   `rclone authorize drive` → copy the token JSON → set
   `RCLONE_DRIVE_TOKEN` in Render env. Without this, Hermes memory resets
   on every restart/spin-down.

## Honest limits
- 512MB is below Hermes' official 1GB minimum. Gateway idle is ~300MB in
  the official image; this slim build removes Node/Chromium/FFmpeg and
  heavy extras, which is the main lever. Heavy tool use may still OOM —
  gateway auto-restarts and state is in Drive.
- 0.1 CPU = slow cold start (Render spin-up ~1 min + Python import).
- Gemini free quota is small for long agent sessions (many model calls
  per turn). Fine for light use; OpenRouter `:free` is the backup.
- No browser tools, no image/TTS extras in this build.
