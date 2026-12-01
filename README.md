# Hippo Platform

Hippo is a family "brain": it remembers what people tell it (threads/notes), reminds them
at the right time, keeps the family's expenses, and links things together.

People talk to Hippo through:

- **Telegram** — the main channel. One bot (`@alfred_qz_bot`), private chats for each family
  member, optionally a family group.
- **Earshot** — a local voice device (`~/projects/earshot`, same Jetson) with its own features.
  With **Connect to Hippo** on (Earshot Settings) its Conversation mode is the conversation with Hippo:
  Hippo answers, Earshot listens and speaks. Captions never reach Hippo.
- **Web admin** — family/user/invite/device management and dashboards (least used).

```
Telegram ──long poll──► Gateway :8000 ◄── Earshot (HTTP ask + WebSocket push)
                          │  dispatch: command → intent → skill → reply
                          ├─► OurCents :8001  expenses, receipts
                          ├─► Thread   :8002  threads, reminders
                          └─► Brain    :8003  weaving, trigger monitor, nudges
Brain ──POST /api/internal/push──► Gateway ──► every channel of the user
```

Architecture details: [doc/Hippo_Architecture_v0.4.md](doc/Hippo_Architecture_v0.4.md).
Everything runs locally as plain processes — there is no Docker.

## Setup (once)

```bash
./setup-local.sh          # Python venvs for the four services + web npm install
cp .env.example .env      # then fill in:
#   OPENAI_API_KEY        intent detection, reminder parsing, chat, voice transcription
#   TELEGRAM_BOT_TOKEN    from @BotFather
#   SECRET_KEY, ADMIN_PASSWORD and the *_API_KEY values: long random strings
```

The web admin needs Node 22+ to build. If `npm` is not on the PATH, `start.sh` skips the
build; Telegram and Earshot work without it.

## Run

Hippo runs as systemd user services and starts at boot, like Earshot (install once):

```bash
scripts/install-autostart.sh        # hippo.target = gateway, ourcents, thread, brain
./status.sh    # health, memory per service, channels (Telegram bot, Earshot devices)
./start.sh     # rebuild the web admin and restart the services
./stop.sh      # stop them (they start again at the next boot)
scripts/install-autostart.sh --remove
```

Services restart by themselves after a crash; logs are in `.logs/<service>.log`. Without the
units, `start.sh` runs the services as plain background processes (with auto-reload).

Memory (Jetson, 7.4 GB shared with Earshot's model): Hippo needs about 330 MB. The local OCR
(~300 MB) and the local embedding model (~400 MB) load when used and leave memory after
`HIPPO_MODEL_IDLE_S` seconds without use (default 600), so the peak is about 1 GB.

Data lives in `data/` (SQLite files, receipts, embedded Qdrant). Delete it to start over.

## First use

1. Open the web admin at http://localhost:8000, log in with `ADMIN_USERNAME` / `ADMIN_PASSWORD`.
2. Settings → Family & Users → **Create your family** → you get a Telegram link `https://t.me/<bot>?start=HIPPO-XXXXXX`.
   Open it on your phone: you are now the family admin.
3. Invite others from Telegram: `/invite 妈妈` (or `邀请 妈妈`) → forward the link.
4. Pair Earshot: send `/earshot` to the bot in a private chat and put the three lines it
   returns into `~/.config/earshot/.env` on the device, then restart Earshot and pick
   on Connect to Hippo in its Settings.

Family group (optional): add the bot to a Telegram group and send `/bindfamily` there.
Family-wide messages then go to the group. To let Hippo see all group messages (for
Observer Mode), disable privacy mode in @BotFather (`/setprivacy` → Disable).

## Talking to Hippo

| | Telegram | Earshot (Conversation, Connect to Hippo) |
|---|---|---|
| Reminder | 明天早上8点提醒我开会 | "明天早上8点提醒我开会" |
| Note | 记一下 周二看牙医 | "记一下 wifi 密码是…" |
| Expense | 午饭花了35 · send a receipt photo | "午饭花了35" |
| Voice | send a voice message (answered in text) | everything is voice |
| Reminder fires | message with ✅ / ⏰ / ✖️ buttons | also spoken while a Conversation session runs; say "知道了" / "十分钟后再提醒" |

A reply always goes back to the channel the question came from. The Earshot speaker is
always the device owner (no voice identification yet).

Bot commands: `/help /threads /find /thread get #id /invite /users /families /status
/setrole /remove /bindfamily /earshot /cancel`.

## AI: local or cloud

Web admin → Settings → Channels & AI: every AI feature can run **locally** (on this machine, private —
the default) or in the **cloud** (OpenAI):

| feature | local |
|---|---|
| Understanding & answers (Telegram + Earshot) | the Qwen model Earshot has loaded — same switch as Earshot's Local/Cloud |
| Telegram voice to text | Earshot's speech recognizer |
| Receipt reading | OCR on this machine + rules; Earshot's Qwen only for items the rules cannot place |
| Memory search | multilingual MiniLM (int8) inside Brain |

Local work follows one pattern: rules first (reminder times, receipt totals and dates, known
stores and items), the small model only for what rules cannot do. Hippo starts Earshot when
it is needed; when local AI is unavailable Hippo says so ("The local AI model is not available right now") and never
switches to the cloud by itself. Any new AI feature must offer both (register it in
`services/gateway/app/services/ai_settings.py`). See `doc/Hippo_Architecture_v0.4.md` §5.

## Tests

```bash
make test                                                     # unit tests of all services
services/gateway/.venv/bin/python scripts/tg-sim/sim.py       # end-to-end Telegram simulation
services/gateway/.venv/bin/python scripts/tg-sim/sim.py --push-only
services/gateway/.venv/bin/python scripts/tg-sim/sim.py --ai local   # all AI on this machine (Earshot running)
```

`tg-sim` starts a private copy of the platform on ports 18000–18003 with a temporary data
directory and a fake Telegram API, onboards virtual users through real invite links and
replays `scripts/tg-sim/scenarios.yaml`. `--ai cloud` (default) needs `OPENAI_API_KEY`; `--ai local`
needs Earshot running with its model loaded.

## Local development

Each Python service has its own venv in `services/<name>/.venv`:

```bash
cd services/gateway && .venv/bin/uvicorn app.main:app --reload --port 8000
cd services/ourcents && .venv/bin/uvicorn main:app --reload --port 8001
cd services/thread   && .venv/bin/uvicorn main:app --reload --port 8002
cd services/brain    && .venv/bin/uvicorn main:app --reload --port 8003
cd web && npm run dev       # http://localhost:5173
```
