# AI Market Analyst

**O'zbekcha o'rnatish yo'riqnomasi: [ORNATISH.md](ORNATISH.md)**

Watches competitors' **public Telegram channels** three times a day, extracts products, prices and
promotions, keeps the history, detects changes, compares them with our own products and reports
through a Telegram bot (in Uzbek). Stage 1: Telegram only.

It is a personal tool: one owner, one laptop, a Claude subscription token and the owner's own
Telegram account in read-only mode. Do not share the token, the session file or the bot.

## How it works

```
Telethon (read only) -> posts -> prefilter -> Claude (batches) -> verified offers -> SQLite
                                                                      |
                       bot <- alerts (rules, no AI) <-----------------+-> reports: facts + AI part
```

- A price is **verified** only if its digits really occur in the post text. Unverified prices never
  reach alerts or facts.
- Changes, comparisons and statistics are plain code. Claude is used for extraction (18 posts per
  call), unclear product matches (at most one successful call per day) and report conclusions.
- At most `MAX_LLM_CALLS_PER_DAY` calls per day, one of them reserved for the daily report. When the
  subscription limit is hit, Claude is paused until it resets and posts wait in the queue.
- Reports have two separate parts: **Faktlar** (database only, every line with a link) and
  **AI xulosalari**, which must cite those facts.

## Setup (Windows, PowerShell)

```powershell
git clone https://github.com/sobirovbacend/ai-market-analyst.git
cd ai-market-analyst
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
.\.venv\Scripts\python -m analyst login
.\.venv\Scripts\python -m analyst check
.\.venv\Scripts\python -m analyst run
```

`.env.example` explains every setting. Values:

| Setting | Where to get it |
|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | `& "$env:USERPROFILE\.local\bin\claude.exe" setup-token`; copy the `sk-ant-oat01-...` token printed by the terminal, not the browser code |
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | https://my.telegram.org → API development tools |
| `BOT_TOKEN` | a new bot from @BotFather |
| `OWNER_ID` | @userinfobot |

`login` asks for the phone number, the code and the 2FA password. Run it yourself and never give
the code to anyone. Then press Start in your bot.

Linux: the same with `python3 -m venv .venv` and `.venv/bin/python`.

## Website

Products, price review, competitors, analytics and reports, at http://localhost:8000. It listens on this
computer only. With `web` alone, adding a channel and creating a report are off: they need `run`.

```powershell
.\.venv\Scripts\python -m analyst set-password
.\.venv\Scripts\python -m analyst run
```

- `set-password` creates the `admin` account (another name: `--user NAME`). Run it again to change a
  forgotten password; that signs out every browser.
- Five wrong passwords block an account for 15 minutes. A session ends after 7 days without use, and
  after 30 days in any case.
- `WEB_PORT` in `.env` changes the port; `off` disables the website.
- The API is in `analyst/web/`, the interface in `frontend/` (React, TypeScript, Vite). The built files
  are in `analyst/web/static/`, so Node.js is only needed to change the interface:

```powershell
.\.venv\Scripts\pip install nodeenv
.\.venv\Scripts\nodeenv -p --prebuilt --node=lts
.\.venv\Scripts\activate
cd frontend
npm ci
npm run build
```

## Accuracy rules

All figures come from code (`analyst/quality.py`, `analyst/analytics.py`), never from Claude.

The Analytics page (tab under Hisobotlar) draws them: each product against its cheapest competitor (one
comparable price is enough; the market median still needs three), prices by day, the most advertised models
(all storage sizes together) and posts per day.

- Prices are compared only through a match the owner confirmed, with the same memory and condition
  (new or used). If either is unknown, the price is shown with the reason but not compared.
- Another currency is converted with the Central Bank (cbu.uz) rate of the post's day; no rate, no comparison.
- A price `SUSPICIOUS_PERCENT` (40) or more away from the usual one waits on the review page.
- Prices older than `STALE_DAYS` (14) stay in the history only.
- The market median needs `MIN_MARKET_PRICES` (3) prices from `MIN_MARKET_COMPETITORS` (2) competitors.
- A used item in another post is another item: for used goods only an edited post is a price change.
- An AI conclusion containing a number that is not in the facts is refused.

After changing the rules in `analyst/attributes.py`, raise `VERSION`: stored prices are then recalculated.
Before a database upgrade the file is copied to `data/backups/`.

## Prices page

The first page answers "what should I charge?". `analyst/pricing.py` compares every product with the cheapest
usable competitor price and suggests the nearest round price below it (steps: $5, 10 000 so'm, 100 RUB; never more
than 2%). It never suggests a price at or below our cost, and nothing changes without a click. A price changed here
changes only in this program, not in the shop or channel.

## Photos

- Our photos are uploaded on the product page (JPEG, PNG, WebP; 10 MB; 20 per product).
- Photos of competitors' posts from the last `IMAGE_DAYS` (14) are downloaded at every check, without
  Claude calls. Their files are deleted after `IMAGE_KEEP_DAYS` (90); the link and fingerprint stay.
- Every picture is decoded and written again as JPEG in `data/images/`, so hidden data (location) is lost.
- A picture posted again is recognised by its perceptual hash. Recognising a product by its photo is the
  next stage: photos do not change matches or prices yet.

## Commands

| Command | Purpose |
|---|---|
| `run` | website + bot + collector + schedule |
| `web` | only the website, no Telegram and no Claude calls |
| `set-password [--user NAME]` | website password (interactive) |
| `login` | create the Telethon session (interactive) |
| `check` | test session, bot token, Claude CLI (one small call), database; JSON, exit code 0 or 1 |
| `backfill <handle> [--days N] [--name NAME] [--own]` | collect one channel's history; adds the channel if it is new |
| `extract [--limit N] [--show]` | extract queued posts; `--show` prints a table for quality checks |
| `report daily\|weekly\|monthly [--print]` | create a report without sending it; charts go to `data/reports/` |
| `photo-trial <folder> <channel>... [--days N] [--photos N]` | find our garments (one subfolder with photos each) in the photos of the named public channels and write `data/trial/natija.html`, where a person marks the right ones. Separate database, no Claude calls; the first run downloads a 94 MB model (Marqo fashionSigLIP, Apache-2.0) |
| `import-products <file>` | load our products (`.xlsx` or `.csv`: name, category, price, currency, storage, condition, color, cost, url; the first four are required) |

`--log-file PATH` changes the log file (default `data/analyst.log`, 3 files of 5 MB). A configuration
error gives exit code 2. `login`, `backfill` and `run` use the Telegram session, so only one of them
can run at a time.

Bot commands: `/add`, `/add_own`, `/channels`, `/products`, `/price`, `/compare`, `/matches`,
`/report`, `/alerts`, `/status`, `/help`. Send an Excel or CSV file to the bot to update our products.

## Running in the background (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
```

It starts at log-on, without a window, and is started again within a minute if it stops.
Remove it with `scripts\uninstall-autostart.ps1`.

The laptop must not sleep. Russian Windows: **Параметры → Система → Питание и батарея → Экран, спящий
режим и время ожидания** → «Переводить устройство в спящий режим» → **Никогда**. For the lid:
**Панель управления → Электропитание → Действия при закрытии крышки → Действие не требуется**.
After sleep or power-off, a missed check and that day's missed reports run once.

Updating the code:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall-autostart.ps1
git pull
.\.venv\Scripts\pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
```

## Security

- `.env` and `data/*.session` are secrets. The session file gives **full access to the Telegram
  account**: keep it only in `data/`, never in git, a cloud folder or a message.
- To revoke the session: Telegram → Настройки → Устройства → select this session → Завершить сеанс.
  Then run `login` again if needed.
- The Telethon wrapper (`ReadOnlyTelegram`) can only look up a public channel and read its posts.
  It does not read dialogs or contacts, join, send, react or mark as read, and it receives no updates.
- Claude runs without tools, MCP servers, plugins, hooks or skills. Post texts go through stdin only.

## Tests

```powershell
.\.venv\Scripts\pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest
```

All tests are offline: a fake Telegram API, a fake `claude` program and a recording bot session.

## Adding a new platform

1. Create `analyst/collectors/<platform>.py` with a class that implements `Collector` from
   `collectors/base.py`: `resolve`, `refresh`, `fetch_new`, `fetch_since`. Return `RawPost` objects and
   raise the errors defined there (`SourceRejected`, `RateLimited`, `SessionInvalid`, `CollectorError`).
2. Set a unique `platform` name. Channels, posts and offers use the same tables.
3. Create it in `build()` in `analyst/__main__.py`. `Service` currently holds one collector; turn it into
   a mapping by platform and choose by `Source.platform`.
4. Links like `https://t.me/<handle>` in `detect.py`, `reports.py` and `bot.py` need a per-platform URL.
5. Add offline tests with a fake client, as in `tests/test_collector.py`.

Other planned changes: to use the Anthropic API, implement `LLM.complete_json` from `analyst/llm.py`;
for PostgreSQL, install a driver and change `DATABASE_URL`.

## Limitations

- Public channels only. Prices shown only in pictures are not read.
- Trends and averages need history: they become useful after a few weeks.
