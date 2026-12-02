# SWAGGY REPLACE BOT

ꜱᴡᴀɢɢʏ ʀᴇᴘʟᴀᴄᴇ ʙᴏᴛ — a production-ready, multi-user Telegram channel post
replacement bot. Every bot user connects **their own Telegram account** and
bulk-replaces links, usernames and normal text across an entire channel's
posts — in place, with formatting preserved.

```
ꜱᴡᴀɢɢʏ ʀᴇᴘʟᴀᴄᴇ ʙᴏᴛ
──────────────────────
ᴡᴇʟᴄᴏᴍᴇ ᴛᴏ ꜱᴡᴀɢɢʏ ʀᴇᴘʟᴀᴄᴇ ʙᴏᴛ.

ᴍᴀɴᴀɢᴇ ᴀɴᴅ ʀᴇᴘʟᴀᴄᴇ ʟɪɴᴋꜱ, ᴜꜱᴇʀɴᴀᴍᴇꜱ ᴀɴᴅ ɴᴏʀᴍᴀʟ ᴛᴇxᴛ ɪɴ ʏᴏᴜʀ ᴛᴇʟᴇɢʀᴀᴍ ᴄʜᴀɴɴᴇʟ ᴘᴏꜱᴛꜱ.

ᴀᴄᴄᴏᴜɴᴛ ꜱᴛᴀᴛᴜꜱ: ɴᴏᴛ ᴄᴏɴɴᴇᴄᴛᴇᴅ
```

## Feature summary

- **Individual account login** per bot user (phone -> OTP -> 2FA) via
  Telethon MTProto; the Bot API side (Aiogram) and the user-session side
  (Telethon) are fully separated.
- **Bulk replacement pairs** — paste 1, 5, 20 or more `OLD:` / `NEW:` pairs
  in ONE message; add more, edit, delete and review them before anything
  runs.
- **Three replacement modes**: Link Replace, Username Replace, Normal Text
  Replace.
- **Channel verification through the user's own account** — existence,
  access and `edit_messages` admin right are checked before scanning. The
  bot account's permissions are never used as a substitute.
- **Read-only scan first**: counts posts, finds matches, shows a preview
  with real before/after samples. Nothing is edited before explicit
  confirmation.
- **Entity-safe in-place editing**: bold, italic, underline, strikethrough,
  spoilers, inline code, code blocks, blockquotes, mentions, text mentions,
  captions and hidden hyperlink destinations are preserved; entity offsets
  are recalculated in UTF-16 code units (Telegram format). No parse_mode is
  ever used to re-render posts.
- **Premium emoji protection (ON by default)**: Telegram Premium custom
  emoji entities (`MessageEntityCustomEmoji`) are detected before any
  replacement and are never deleted, corrupted, converted to normal emoji
  or displaced. Replacement matches that would partially overlap or
  completely cover a custom emoji are skipped individually (the rest of the
  message still gets its safe replacements), document IDs and emoji text
  survive byte-for-byte, and every edited post that carried custom emojis is
  read back from Telegram to confirm preservation (see
  "Premium emoji protection workflow" below).
- **Button support**: URL-button texts and destinations are updated too;
  posts whose only match is inside a hidden link are found and fixed.
- **No cascades**: all pairs are applied in one deterministic single pass
  over the original text (longest match wins, pair order as tiebreak).
- **Live progress** with a clean percentage bar, throttled edits, and a
  final report matching the spec arithmetic (`skipped = scanned - updated -
  failed`).
- **FloodWait compliance**: Telegram-mandated waits are always respected and
  shown to the user; temporary network failures use bounded exponential
  backoff; permanent permission errors are reported, never retried forever.
- **Multi-user isolation**: one Telethon client, one encrypted session, one
  workflow, one job per user; per-user locks; database-level ownership
  checks.
- **Secure storage**: Telethon sessions are Fernet-encrypted at rest in
  MongoDB Atlas; OTP codes and 2FA passwords are never stored or logged and
  their chat messages are deleted best-effort; pending logins expire via
  MongoDB TTL.
- **Owner access control**: the `OWNER_ID` Config Var gates the owner-only
  `/stats` command behind a reusable, fail-closed authorization check
  (`app/security/owner.py`); everyone else gets a clear small-caps
  access-denied message. No id is ever hardcoded.
- **Activity logging**: the `LOGGER_ID` Config Var turns a Telegram group
  into the bot's activity log (startup/shutdown, login/logout, replacement
  task start/finish, skipped posts and Premium Emoji Protection skips,
  important errors). Logging is NON-BLOCKING fire-and-forget: events are
  queued on a bounded backlog and delivered by a single background worker,
  so an unavailable, slow or rate-limited logger group can never delay a
  user operation (previously a send could stall the caller for up to the
  10 s send timeout). Logger failures are fully contained and can never
  crash the bot; FloodWait responses are honoured once with a bounded
  background pause; overflow drops are counted and reported in the next
  successful log; the backlog is flushed during shutdown so important
  final events are not silently lost. OTPs, passwords, session strings,
  API_HASH, BOT_TOKEN, encryption keys and raw phone numbers never reach
  the log (masked phone only, exception type names only).
- **Heroku-ready**: worker dyno, Mongo-backed persistence (no local session
  files), interrupted-job marking after dyno restarts, optional health
  endpoint for web dynos, and a hard single-poller guarantee (`POLL_UPDATES`
  makes the web process unable to duplicate polling even if both dynos are
  accidentally scaled).
- **UI**: Unicode small-caps typography everywhere, zero emojis, consistent
  symbol set (`‹ › ＋ × ✓ • | ─ → ≡`), Back/Cancel on every step, user data
  always rendered verbatim.

## Architecture

```
                Bot API (polling)                 MTProto (user sessions)
 ┌─────────┐  ◄──────────────────────►  ┌──────────────────────────────┐
 │ Telegram │                            │  Telethon client per user    │
 │  users   │  ┌────────────────────┐    │  - login (phone/OTP/2FA)     │
 └─────────┘  │  Aiogram 3 handlers │    │  - scan + edit channel posts │
              │  - routers / UI     │    └──────────────┬───────────────┘
              │  - workflows        │                   │
              │  - rate limiting    │                   │
              └─────────┬───────────┘                   │
                        │                               │
                        ▼                               ▼
              ┌────────────────────┐          ┌────────────────────────┐
              │  Job manager       │          │ MongoDB Atlas          │
              │  - one job/user    │          │ users                  │
              │  - progress/reports│          │ telegram_sessions (enc)│
              │  - cancellation    │          │ pending_logins (TTL)   │
              └────────────────────┘          │ replacement_jobs       │
                                              │ replacement_history    │
                                              └────────────────────────┘
```

### Module map

| Path | Responsibility |
| --- | --- |
| `main.py` | Entry point: config, logging, Mongo, dispatcher wiring, single-poller process control, polling/standby, graceful shutdown, health server |
| `app/config.py` | All configuration from env vars, validated at startup (required vars fail fast; OWNER_ID / LOGGER_ID parsed fail-closed) |
| `app/security/encryption.py` | Fernet session cipher (accepts a Fernet key or derives one from a passphrase) |
| `app/security/owner.py` | Reusable OWNER_ID authorization gate (fail-closed, clear denial messages) |
| `app/monitoring/activity.py` | ActivityLogger: best-effort event delivery to the LOGGER_ID chat with flood guard, timeout and total failure containment |
| `app/utils/helpers.py` | Pure helpers: phone masking, input validation, progress bar, chunks |
| `app/workflow/states.py` | Per-user interactive state machine + per-user locks (framework-free) |
| `app/engine/parser.py` | Bulk `OLD:`/`NEW:` parser with structured, user-explainable errors |
| `app/engine/validation.py` | Final pair validation: duplicates, overlaps, empty values |
| `app/engine/utf16.py` | UTF-16 code-unit offset math shared by the entity engine and emoji protection |
| `app/engine/emoji_protection.py` | Premium custom-emoji detection, overlap policy (skip unsafe matches), preservation fingerprints |
| `app/engine/entities.py` | UTF-16 entity-offset engine: single-pass replacement + entity remapping + hidden-URL updates + emoji preservation audit |
| `app/engine/replacement.py` | Telethon channel resolution, permission verification, scan + replace phases, markup builder, post-edit emoji read-back, FloodWait/backoff |
| `app/ui/text.py` | Every user-facing string (small-caps, no emojis) |
| `app/ui/keyboards.py` | Inline keyboards + callback-data registry |
| `app/database/mongo.py` | Motor client, indexes (incl. TTL), ping with retries |
| `app/database/repositories.py` | users / telegram_sessions / pending_logins / replacement_jobs / replacement_history |
| `app/sessions/manager.py` | Encrypted session storage, per-user clients, login lifecycle, logout/revocation |
| `app/jobs/manager.py` | Background scan/replace tasks, one active job per user, global semaphore, startup recovery |
| `app/jobs/reporter.py` | Throttled progress edits with TelegramRetryAfter handling |
| `app/handlers/*` | Aiogram routers: start/help/cancel, owner `/stats`, login, logout, replacement flow, pair management, text dispatch, global error handler |
| `tests/` | 227 test functions (235 collected test cases; 8 come from parametrized cases) covering parser, entities, emoji protection, validation, UI typography, isolation, engine flow, owner authorization, activity logging, env config, router-dispatch ordering |

## Premium emoji protection workflow

Telegram Premium custom emojis are `MessageEntityCustomEmoji` entities that
reference a sticker document by `document_id`. The visible text under the
entity is the emoji's native counterpart; rewriting that text destroys the
premium emoji. The bot therefore runs a dedicated protection layer
(`app/engine/emoji_protection.py`) on every message, ON by default:

1. **Detection** — all custom emoji ranges are located on the original
   message text (UTF-16 offsets converted to text coordinates).
2. **Overlap policy, per match** — each replacement match is decided
   INDEPENDENTLY:
   - match entirely before an emoji -> allowed;
   - match entirely after an emoji -> allowed;
   - match not touching an emoji -> allowed, emoji is remapped to its new
     position with its exact `document_id` and text;
   - match partially overlaps an emoji -> THAT match is skipped;
   - match completely covers an emoji -> THAT match is skipped.
   One unsafe match never cancels other safe matches in the same message
   and never causes the whole message to be dropped.
3. **Preservation audit** — after the text is rebuilt, every custom emoji
   entity is verified to carry its original `document_id` and its original
   decorated text; if anything cannot be guaranteed the whole post is
   skipped (`formatting_unsafe`) instead of shipping a corrupted emoji.
   Document IDs are never fabricated and never altered.
4. **Post-edit read-back** — every edited post that carried custom emojis
   is fetched back from Telegram once (FloodWait respected). Preservation
   is only counted when the resulting Telegram message still carries the
   same custom emoji document IDs with the same decorated text.
5. **Report** — the final report gains a `PREMIUM EMOJI PROTECTION`
   section (rendered when relevant):

```
ᴘʀᴇᴍɪᴜᴍ ᴇᴍᴏᴊɪ ᴘʀᴏᴛᴇᴄᴛɪᴏɴ
────────────────────
ᴍᴇꜱꜱᴀɢᴇꜱ ᴄᴏɴᴛᴀɪɴɪɴɢ ᴘʀᴇᴍɪᴜᴍ ᴇᴍᴏᴊɪꜱ: 25
ᴘʀᴇᴍɪᴜᴍ ᴇᴍᴏᴊɪꜱ ᴘʀᴇꜱᴇʀᴠᴇᴅ: 38
ᴜɴꜱᴀꜰᴇ ʀᴇᴘʟᴀᴄᴇᴍᴇɴᴛꜱ ꜱᴋɪᴘᴘᴇᴅ: 4
ᴏᴛʜᴇʀ ʀᴇᴘʟᴀᴄᴇᴍᴇɴᴛꜱ ᴄᴏᴍᴘʟᴇᴛᴇᴅ: 120
```

Scope notes: "messages containing premium emojis" counts posts processed by
the replacement phase (posts with emojis that never matched are untouched
and not listed); "preserved" numbers come exclusively from confirmed
read-backs, never from assumptions. Preview samples are protection-aware:
posts whose every match is protected are shown as skipped before you
confirm anything.

The switch is modular: `Config.PROTECT_CUSTOM_EMOJI` (env
`PROTECT_CUSTOM_EMOJI`, default ON). No UI setting was added in this
update; a future ON/OFF toggle can reuse the same flag.

## Requirements

- Python 3.11 (a `.python-version` file containing `3.11` is included for
  Heroku — the buildpack resolves the latest available 3.11 patch at each
  build, so the pin can never go stale)
- A Telegram **bot token** (from [@BotFather](https://t.me/BotFather))
- Telegram **api_id / api_hash** (from [my.telegram.org](https://my.telegram.org) -> API development tools)
- A **MongoDB Atlas** cluster (free M0 tier is sufficient)
- A Heroku app (Eco/Basic dyno is enough; a worker dyno runs the bot)

## 1. Telegram API credentials

1. Visit <https://my.telegram.org> and log in with your account.
2. Open **API development tools** and create an application.
3. Note `api_id` (integer) and `api_hash` (hex string).
4. Create the bot itself via [@BotFather](https://t.me/BotFather): `/newbot`
   and copy the token (`123456:AA...`).

> The bot uses api_id/api_hash only for the **users'** Telethon logins and
> the bot token for the Bot API side. Never commit these values.

## 2. MongoDB Atlas setup

1. Create a free cluster at <https://cloud.mongodb.com>.
2. **Database Access**: create a user (username + password).
3. **Network Access**: allow your server / `0.0.0.0/0` (Heroku dynos have
   dynamic egress IPs).
4. Click **Connect -> Drivers** and copy the SRV URI, e.g.
   `mongodb+srv://USER:PASSWORD@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority`

Collections (`users`, `telegram_sessions`, `pending_logins`,
`replacement_jobs`, `replacement_history`) and all indexes — including the
TTL index for pending logins — are created automatically on first start.

## 3. Session encryption key

Generate a strong Fernet key once and reuse it (rotating it invalidates all
stored sessions):

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Any strong passphrase also works: if the value is not a valid Fernet key the
app derives one from it with SHA-256. The key must stay stable across
restarts, otherwise stored sessions cannot be decrypted (users are then
asked to log in again).

## 4. Run locally

```bash
cd swaggy-replace-bot
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

cp .env.example .env         # fill in the five required values
python main.py
```

The bot starts polling; open your bot in Telegram and send `/start`.

## 5. Deploy to Heroku (exact commands)

```bash
# one-time login
heroku login

# create the app (replace swaggy-replace-bot with a unique name)
heroku create swaggy-replace-bot --stack heroku-24

# configuration (Config Vars - never hardcode credentials)
heroku config:set BOT_TOKEN="123456:AA..." -a swaggy-replace-bot
heroku config:set API_ID=12345 -a swaggy-replace-bot
heroku config:set API_HASH="0123456789abcdef0123456789abcdef" -a swaggy-replace-bot
heroku config:set MONGO_URI="mongodb+srv://USER:PASSWORD@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority" -a swaggy-replace-bot
heroku config:set SESSION_ENCRYPTION_KEY="PASTE-FERNET-KEY-HERE" -a swaggy-replace-bot

# additional (recommended)
heroku config:set OWNER_ID="123456789" -a swaggy-replace-bot          # your Telegram user id -> enables /stats
heroku config:set LOGGER_ID="-1001234567890" -a swaggy-replace-bot    # logger group/channel id -> enables activity logs

# optional
heroku config:set PROTECT_CUSTOM_EMOJI=1 -a swaggy-replace-bot        # default ON; 0/false disables

# deploy
git init
git add .
git commit -m "SWAGGY REPLACE BOT"
git branch -M main
heroku git:remote -a swaggy-replace-bot
git push heroku main

# scale: ONE process runs the bot (polling needs no web router)
heroku ps:scale worker=1 web=0 -a swaggy-replace-bot

# follow the logs
heroku logs --tail -a swaggy-replace-bot
```

#### SAFE PROCESS CONFIGURATION (read before scaling)

The `Procfile` defines two process types that run the same codebase with
one decisive difference: the `worker` process polls Telegram updates, the
`web` process starts with `POLL_UPDATES=0` and therefore CANNOT poll — it
only serves the tiny health endpoint on `$PORT` (and skips job recovery,
so it can never mark a running worker's jobs as interrupted). This makes
duplicate polling structurally impossible, even if both dynos are scaled
by mistake at the same time.

- REQUIRED: `heroku ps:scale worker=1 web=0` — the worker polls, no web
  dyno. This is the expected configuration and the `app.json` default
  formation (`worker: 1`, `web: 0`).
- If you additionally want a web dyno (e.g. uptime pinging),
  `heroku ps:scale worker=1 web=1` is now SAFE: the web dyno stands by on
  `$PORT` and never touches Telegram updates or job records. It consumes
  an extra dyno for nothing, though — keep it at 0 unless you need it.
- NEVER scale `worker=2` or higher: a second worker WOULD poll (every
  process with `POLL_UPDATES` unset defaults to polling) and Telegram's
  getUpdates long-polling would make the second poller fail with
  `409 Conflict`. Exactly one worker, always.
- Check the current formation any time with `heroku ps -a swaggy-replace-bot`;
  fix it with the exact commands above.
- Long-running replacement jobs live inside the single worker process.
  Heroku restarts (deploys, `heroku ps:restart`, config changes) interrupt
  them; the job is then honestly marked `interrupted` in the database on
  the next boot and reported as such. This is the documented trade-off of
  the one-process architecture — no duplicate-polling risk is taken to
  avoid it.
- `app.json` is included, so the repository can also be deployed with the
  Heroku Dashboard / "Deploy to Heroku" button flow; it pre-registers the
  config vars and pins the safe formation (`worker: 1`, `web: 0`).
- Dyno restarts are safe: polling simply resumes, encrypted sessions live in
  MongoDB (never on the ephemeral filesystem), and replacement jobs left
  running by the old dyno are marked `interrupted` on the next boot and
  reported honestly.

## Configuration variables

| Variable | Required | Description |
| --- | --- | --- |
| `BOT_TOKEN` | yes | Bot token from @BotFather |
| `API_ID` | yes | Telegram api_id (integer) |
| `API_HASH` | yes | Telegram api_hash |
| `MONGO_URI` | yes | MongoDB Atlas connection string |
| `SESSION_ENCRYPTION_KEY` | yes | Fernet key or stable passphrase for encrypting sessions |
| `OWNER_ID` | no | Telegram numeric user id of the bot owner; enables the owner-only `/stats` command (unset = disabled, fail-closed) |
| `LOGGER_ID` | no | Telegram chat id of the logger group/channel for activity logs (supergroup ids look like `-100...`); unset = logging disabled |
| `DB_NAME` | no | Mongo database name (default `swaggy_replace_bot`) |
| `PORT` | no | Set automatically by Heroku for web dynos; enables the health endpoint |
| `POLL_UPDATES` | no | Update-polling switch (default `1`). The web Procfile process sets `POLL_UPDATES=0` automatically — do not override it manually |
| `PROTECT_CUSTOM_EMOJI` | no | Premium emoji protection switch (default ON; `0`/`false`/`no`/`off` disables) |

Missing required variables stop the boot with a clear error naming the
variable. `OWNER_ID` / `LOGGER_ID` are handled fail-closed: unset OR invalid
(non-integer) values simply disable the related feature with a loud warning
— an invalid `OWNER_ID` can never grant access to a wrong user.

## Owner authorization and activity logging

**OWNER_ID.** `app/security/owner.py` exposes one reusable gate,
`guard_owner(event, deps)`: it returns True only for the configured owner
and answers everyone else with `ᴏᴡɴᴇʀ ᴀᴄᴄᴇꜱꜱ ᴅᴇɴɪᴇᴅ.` (or
`ᴏᴡɴᴇʀ ʀᴇꜱᴛʀɪᴄᴛᴇᴅ.` when no owner is configured) before the handler runs.
Currently the only owner-restricted surface is `/stats`, a one-screen
aggregate overview (user / session / job counters and the protection
switch state) — no admin panel, no other owner commands. Future
owner-restricted functionality should reuse the same gate.

**LOGGER_ID.** `app/monitoring/activity.py` sends activity events to the
configured chat:

- bot start/stop (with process role, protection and owner state),
- login code sent / account connected / login failed / account disconnected
  (user id + MASKED phone only),
- replacement task start and finish (operation type, user, channel, mode,
  updated / skipped / failed / pair counts),
- Premium Emoji Protection skips (unsafe matches skipped, posts left
  untouched),
- important errors (exception type name only — never the exception text,
  which can embed user input).

Guarantees: every send is time-boxed (10s), rate-guarded (max 20/min, the
drop count is reported in the next successful message) and fully wrapped in
error handling — an unavailable group, an invalid `LOGGER_ID`, Telegram API
errors or FloodWaits on the logger chat degrade to a no-op and can never
crash, block or slow the main bot.

**Rotating `SESSION_ENCRYPTION_KEY`.** Sessions are Fernet-encrypted before
MongoDB storage and decrypted only when a client is materialised. Changing
the key is safe but not transparent: existing encrypted sessions stop
decrypting (`InvalidToken`), the bot logs the cause loudly, removes the
unusable record and marks the user disconnected — every affected user
simply logs in again. Nothing is silently corrupted, and no session string
is ever logged or exposed.

Tuning knobs (pair limits, delays, batch sizes, FloodWait caps) live as
sensible, documented defaults in `app/config.py` and can be edited there if
needed.

## User workflow (what users see)

1. `/start` -> welcome screen with account status.
2. `[ ʟᴏɢɪɴ ᴀᴄᴄᴏᴜɴᴛ ]` -> phone number -> Telegram login code -> (optional)
   2FA password -> `ᴀᴄᴄᴏᴜɴᴛ ᴄᴏɴɴᴇᴄᴛᴇᴅ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ`.
3. `[ ꜱᴛᴀʀᴛ ʀᴇᴘʟᴀᴄᴇᴍᴇɴᴛ ]` -> choose Link / Username / Normal Text replace.
4. Enter the channel ID (`-100123456789`, group `-...`, or `@username`).
   The user's own account is used to verify access and edit rights.
5. Paste any number of `OLD:`/`NEW:` pairs in one message; add more, edit or
   delete pairs; press `[ ✓ ᴅᴏɴᴇ ]`.
6. The bot scans (read-only), then shows a preview with matching-post counts
   and real before/after samples.
7. `[ ✓ ᴄᴏɴꜰɪʀᴍ ʀᴇᴘʟᴀᴄᴇ ]` -> live progress with a percentage bar and a
   `[ × ᴄᴀɴᴄᴇʟ ]` button (cancellation asks for confirmation and never
   reverts already-updated posts).
8. Final report: scanned / matching / updated / skipped / failed / pairs,
   a PREMIUM EMOJI PROTECTION section when premium emojis were involved,
   reason summary, `[ ᴠɪᴇᴡ ꜰᴀɪʟᴇᴅ ᴘᴏꜱᴛꜱ ]` and `[ ʙᴀᴄᴋ ᴛᴏ ᴍᴀɪɴ ᴍᴇɴᴜ ]`.
9. `[ ʟᴏɢᴏᴜᴛ ᴀᴄᴄᴏᴜɴᴛ ]` -> confirmation -> the Telegram authorization is
   revoked, the encrypted session deleted, and every login artifact cleared.

### Navigation map (Back / Cancel semantics)

Back always leads to the actual previous step and never deletes entered
data. Cancel is the only control that clears the workflow (and it asks for
confirmation while an operation is running).

| Screen | Back goes to | Cancel does |
| --- | --- | --- |
| Mode selection | Main menu (workflow data kept) | Clears the workflow |
| Channel input | Mode selection (pairs/channel kept) | Clears the workflow |
| Pair input | Channel screen, or the review screen when opened via Add More Pairs | Clears the workflow |
| Pair review | Pair input | Clears the workflow |
| Edit pair (list / field / value) | Review / field choice of the same pair | Clears the workflow |
| Delete pair (list / confirm) | Review / delete list | Clears the workflow |
| Preview | Edit Pairs -> review (releases the awaiting scan) | Clears the workflow |
| Running job | (no back) | Confirmation -> stops after the current post |
| Login steps | (cancel login) | Drops the pending login, back to the menu |

Going back never re-sends anything to Telegram and never restarts a scan by
itself; a new scan only starts when you press `[ ✓ ᴅᴏɴᴇ ]` again.

## Security model

- Sessions are stored **only** as Fernet-encrypted strings in MongoDB; they
  are never logged, never sent to chats, never written to disk.
- OTP codes and 2FA passwords live in memory for the duration of a single
  handler call, are never logged, and the user's message containing them is
  deleted best-effort.
- Pending logins expire after 10 minutes (MongoDB TTL + application check);
  a dyno restart cannot leave a half-finished login "zombie".
- Login recovery after a restart: clicking LOGIN resumes the stored OTP
  step by replaying the stored phone + phone_code_hash on a fresh
  Telethon client (the code itself is never re-sent or stored). A pending
  2FA step cannot survive a restart (the password check is bound to the
  auth session that consumed the code), so the stale record is cleared
  immediately and the user starts a fresh login — nobody is ever stuck on
  "login in progress". OTP codes and 2FA passwords are never stored,
  never logged, and their chat messages are deleted best-effort.
- Every database query for per-user data filters by the bot `user_id`;
  every callback checks workflow ownership; a user can never touch another
  user's session, workflow or job.
- Owner-restricted functionality is gated by the reusable fail-closed
  `OWNER_ID` check; unauthorized users receive the denial message and no
  data (aggregate counters are shown to the owner only).
- The activity logger carries no secrets: masked phones, fixed reason
  categories, exception type names — never OTPs, passwords, session
  strings, encryption keys, raw phones or exception texts.
- One active job per user, a global concurrency cap, and a per-user
  rate limit on updates protect Telegram and the dyno from abuse.
- Posts are counted as updated **only** after Telegram confirms the edit.

## Telegram API limitations (honest notes)

- **Editable content**: text posts and media captions (photo/video/document/
  audio). Service messages, polls and games cannot be text-edited and are
  reported as skipped/unsupported.
- **Albums**: every album item is a separate message with its own caption
  and is edited individually.
- **Editing rights**: the connected account needs `edit_messages` admin
  rights (or channel ownership). This is verified per channel before
  scanning.
- **Voice/video notes** have no captions to replace.
- **Buttons**: URL buttons get text + destination updated. Other button
  types (callback, switch_inline, ...) only get their label updated; if
  Telegram rejects a markup update, the text edit still proceeds and the
  failure is noted.
- **Rate limits**: Telegram enforces per-account edit rates (roughly tens of
  edits per minute). The engine spaces edits (`EDIT_DELAY_SECONDS`), auto-
  waits for FloodWait as long as Telegram demands, and reports the wait to
  the user. Very large channels take proportionally long — that is
  Telegram's limit, not a bug.
- **Premium/custom emoji**: protected by the dedicated layer described in
  "Premium emoji protection workflow" — unsafe matches are skipped per
  match, document IDs and emoji text are preserved, and preservation is
  only claimed after a post-edit read-back from Telegram. Posts whose only
  matches overlap emojis are left completely untouched and counted as
  skipped (`every match overlaps a premium emoji`).
- **Premium emoji read-back cost**: one extra `get_messages` request per
  edited post that contained custom emojis (only those posts). This is the
  price of honestly confirming preservation instead of assuming it.
- **Cannot verify live Telegram behaviour in CI**: the automated tests use
  real `MessageEntityCustomEmoji` objects against the exact Telethon 1.36
  API used in production (`edit_message(..., formatting_entities=...)`,
  `to_dict()` round-trip), but actual on-server behaviour (e.g. whether
  Telegram ever normalises an emoji's decorated text or strips entities for
  a non-premium editor) can only be confirmed against real Telegram. If
  that ever happens, the read-back reports it as an entity preservation
  failure instead of silently claiming success.
- **Activity-log delivery is best-effort**: while the logger group is
  unreachable, rate-limited or the backlog overflows, events are dropped
  (never re-sent later) and the drop count is reported in the next
  successful log message. The logger never retries indefinitely and never
  blocks user operations — by design this trades completeness for
  responsiveness.
- **Matching is case-insensitive** (links/`@usernames` are case-insensitive
  in Telegram anyway; promo codes match regardless of case). Entered values
  themselves are always preserved exactly.
- **Login recovery**: an OTP step can be continued after a dyno restart
  (the bot replays the stored phone and phone_code_hash on a fresh
  Telethon client, without re-sending the code); a 2FA step cannot
  (Telegram binds the password check to the session that consumed the
  code) — the stale pending record is cleared at once and the user starts
  a fresh login.

## Testing

Automated tests (no Telegram account needed):

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest -v
```

235 test cases (227 test functions; 8 cases come from parametrized
required-var and boolean-switch groups) cover: bulk parsing
(valid/invalid/duplicates/limits), UTF-16
entity math (astral chars, stretched/collapsed entities, hidden-URL updates,
real Telethon round-trip), premium emoji protection (all 16 spec cases with
real `MessageEntityCustomEmoji` objects: replacement before/after/over/
covering emojis, multiple emojis, multiple pairs and matches, Unicode
before emojis, formatted text, hidden URLs alongside emojis, changing
lengths, UTF-16 recalculation, unsafe-vs-safe independence, no-entity and
unremappable-entity messages; post-edit read-back confirmation, damage and
unavailability paths; protection switch ON/OFF; report rendering; config
defaults and env switch), pair validation, small-caps typography + a
source-level no-emoji scan, session encryption (round-trip, wrong-key
`InvalidToken`, key-rotation consequence: loud failure + forced re-login,
encrypted-at-rest storage), environment configuration (missing required
vars, invalid values, fail-closed OWNER_ID / LOGGER_ID parsing,
PROTECT_CUSTOM_EMOJI and POLL_UPDATES switches, no-hardcode source scan),
owner authorization (matching, denial for strangers, fail-closed when
unset, denial without data leaks on `/stats`), the activity logger
(non-blocking fire-and-forget delivery to the LOGGER_ID chat, immediate
return while the logger group hangs, flush/close drain on shutdown, masked-phone
privacy, exception-type-only error reports, broken-group / FloodWait /
timeout tolerance, bounded FloodWait retry in the background worker,
flood guard + bounded backlog with reported overflow drops, worker crash
containment + restart, single-worker reuse, disabled-logger no-op,
JobManager surviving a totally broken logger), workflow isolation,
job-state arithmetic, channel permission verification, the full replace/scan
flow against a fake Telethon client (including cancellation and FloodWait
retry), login recovery after restarts (OTP resume, 2FA cleanup, stale
pending removal, secret-non-storage) and Back/Cancel navigation (data
preservation across the whole reverse chain, awaiting-job release,
no-dead-button coverage of every keyboard). Two regression groups from the
final release audit: real-router dispatch ordering (an exact-match callback
such as the pair-edit value prompt's Back/Cancel can never be shadowed by an
earlier `startswith` handler - checked for every router) and logger drop
accounting (the drop counter survives a failed delivery and is reported by
the next successful message; the shutdown flush deadline covers at least one
full send timeout).

### Manual test checklist

Before going live, walk through this list with two test accounts and a
private test channel you administer (never test on channels you do not
own):

1. New user `/start` -> welcome + NOT CONNECTED.
2. LOGIN ACCOUNT -> phone accepted -> code received (Telegram app).
3. Wrong code rejected without losing the flow; correct code proceeds.
4. 2FA account: password step appears; wrong password rejected.
5. Session stored; `/start` again shows CONNECTED with masked phone.
6. Restart the dyno (`heroku ps:restart`) -> still CONNECTED.
7. Restart the dyno mid-login at the code step -> tapping LOGIN resumes
   the OTP prompt with the same phone; the correct code completes login.
8. Restart the dyno at the 2FA step -> tapping LOGIN clears the stale
   state and offers a fresh phone prompt (never "login in progress").
9. Second account logs in independently; both can run flows simultaneously.
10. Account A never sees B's buttons/state (separate chats).
11. LOGOUT revokes and deletes; replacement then demands re-login.
12. Link Replace end-to-end on a test channel.
13. Username Replace end-to-end.
14. Normal Text Replace end-to-end.
15. 10+ pairs pasted in one message all detected.
16. ADD MORE PAIRS merges without duplicates; Back from that input
    returns to the review with every pair intact.
17. EDIT PAIR changes OLD and NEW values; Back from the value prompt and
    from the edit list keeps all pairs.
18. DELETE PAIR removes exactly the chosen pair; Back from the delete
    list keeps all pairs.
19. Back chain review -> pair input -> channel -> mode keeps the pairs,
    the channel and the mode at every step (nothing resets).
20. Cancel clears the workflow (distinct behaviour from Back).
21. Malformed input reports exact pair errors and keeps valid pairs.
22. Scan counts + preview before/after samples.
23. No post is edited before CONFIRM REPLACE.
24. Bold/italic/code formatting preserved after replacement.
25. Hidden text_link destinations updated to the NEW URL.
26. Premium emoji post: replace text BEFORE/AFTER the emoji -> emoji still
    renders, document ID intact, position correct.
27. Premium emoji post whose match covers the emoji -> post untouched,
    counted as unsafe-skipped in the report's protection section.
28. Mixed post (safe + unsafe matches) -> safe text replaced, emoji intact.
29. FloodWait (large batch) pauses with a visible note and resumes.
30. Progress updates in place (no message spam).
31. Final report numbers add up (updated + skipped + failed = scanned).
32. `heroku ps:restart` mid-job -> job marked interrupted, bot healthy.
33. Fresh `git push heroku main` deploy starts cleanly (check `heroku logs`).

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `Configuration error: Missing required environment variable ...` | Set all five required config vars (`heroku config:set ...`). |
| Mongo connection retries in logs | Check Atlas network access (allow dyno IPs / `0.0.0.0/0`) and the URI. |
| `YOUR SESSION IS NO LONGER VALID` | The SESSION_ENCRYPTION_KEY changed or Telegram revoked the auth; log in again. |
| `OWNER ID IS NOT CONFIGURED` warnings on boot | OWNER_ID unset or not an integer — owner commands disabled. Set it with `heroku config:set OWNER_ID=<your numeric user id>`. |
| Logger group receives nothing | LOGGER_ID unset/invalid, or the bot was not added to the logger group (check boot warnings; the bot logs one startup message when healthy). |
| `Telegram asks to wait Ns` during a job | Normal FloodWait compliance; the job resumes automatically. |
| Channel rejected at step 4 | The account is not an admin with edit rights, the ID is wrong, or the entity is not cached (the dialog scan fallback needs the account to have seen the channel). |
| Nothing replaced in posts with buttons-only links | Check the failed-posts view; some markup updates are rejected by Telegram for non-URL buttons — the text edit still applies. |
| Bot silent after deploy | Ensure exactly one dyno is scaled (`heroku ps:scale worker=1 web=0`) and check `heroku logs --tail`. |
| Repeated `409 Conflict` / `Terminated by other getUpdates request` in logs | A second POLLING process exists (e.g. `worker=2`). Fix: `heroku ps:scale worker=1 web=0` — a web dyno can never poll (`POLL_UPDATES=0`). |
| `ʏᴏᴜʀ ʟᴏɢɪɴ ꜱᴇꜱꜱɪᴏɴ ᴇxᴘɪʀᴇᴅ` right after tapping LOGIN | The previous pending login had expired or was left at the 2FA step before a restart; the bot cleared it automatically — just start the login again. |

## Repository layout

```
swaggy-replace-bot/
├── main.py                  # entry point + single-poller process control
├── Procfile                 # worker (polls) + web (POLL_UPDATES=0, never polls)
├── .python-version          # 3.11 (Heroku resolves the latest 3.11 patch)
├── requirements.txt         # pinned runtime dependencies
├── requirements-dev.txt     # pytest
├── app.json                 # Heroku manifest (config vars + formation)
├── .env.example             # local development template
├── .gitignore
├── app/
│   ├── config.py
│   ├── monitoring/activity.py    # LOGGER_ID activity logger
│   ├── security/{encryption,owner}.py
│   ├── utils/helpers.py
│   ├── workflow/states.py
│   ├── engine/{parser,validation,utf16,emoji_protection,entities,replacement}.py
│   ├── ui/{text,keyboards}.py
│   ├── database/{mongo,repositories}.py
│   ├── sessions/manager.py
│   ├── jobs/{state,reporter,manager}.py
│   └── handlers/{common,start,owner,login,logout,replacement,pairs,text_dispatch,errors}.py
└── tests/                   # 227 test functions (235 collected cases) + conftest + fakes
```
