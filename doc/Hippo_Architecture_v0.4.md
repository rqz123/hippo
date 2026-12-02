# Hippo Architecture v0.4 — Telegram + Earshot (Connect to Hippo), local / cloud AI

Date: 2026-11-29. The project was called Alfred until 2026-11-29.
v0.3 (2026-11-15) replaced WhatsApp with Telegram; v0.4 adds Earshot as ears and mouth
(Connect to Hippo) and the local / cloud AI choice for every AI feature (§4, §5). Brain, Thread and OurCents internals are
unchanged except for the identity key and the AI client.

## 1. What changed

| v0.2 | v0.3 |
|---|---|
| WhatsApp Web bridge (Node, QR linking) or Cloud API | Telegram Bot (long polling) |
| A user = a WhatsApp phone number, everywhere | A user = `usr_<hex>`; channels are bindings |
| `if whatsapp_mode == "bridge"` in 6 places | One channel layer: `app/channels/*` + `delivery_service` |
| Text quick replies `[Done] [Snooze]` | Telegram inline buttons; spoken answers on Earshot |
| Docker compose (unused) | Plain processes: `start.sh` / `stop.sh` / `status.sh` |
| wa-sim (fake bridge) | `scripts/tg-sim` (fake Telegram Bot API, real services) |
| — | Earshot voice channel |

## 2. Identity

Gateway tables (`services/gateway/app/models/account.py`):

- `hippo_families(id fam_…, name)`
- `hippo_users(id usr_…, display_name, role admin|user, family_id, invited_by, joined_at)`
- `channel_bindings(user_id, channel, address, chat_id, username, enabled)` — unique
  `(channel, address)`. `telegram`: address = Telegram user id. `earshot`: address = device id.
- `telegram_groups(chat_id, family_id)` — a family's group chat (`/bindfamily`).
- `earshot_devices(device_id, api_key_hash, user_id, speak_pushes, last_seen)`.
- `invite_tokens(token_id HIPPO-XXXXXX, family_id, invitee_name, role, status, expires_at)`.

Joining is invite-only. The first admin comes from the web admin ("Create your family" →
`POST /api/hippo/bootstrap` → admin invite link). Every invite is a Telegram deep link
`https://t.me/<bot>?start=<token>`; opening it sends `/start <token>`, which creates the user
and binds the Telegram account.

Skill contract (`POST /hippo/execute`, all services):

```json
{"request_id", "user_id": "usr_…", "family_id": "fam_…", "user_name", "source": "telegram|voice",
 "intent", "entities", "session": {"conversation_id"}, "timestamp"}
```

- Thread stores `triggerSource = user_id` and a new `familyId` column; its trigger listings
  now return the real `family_id` (Brain's arbiter and weaving use it).
- OurCents maps Hippo ids to its own integer ids automatically (`hippo_families`,
  `hippo_links`); the old `phone_mappings` and `/phone/bind` are gone. The web admin gets an
  OurCents token through `POST /api/hippo/ourcents-token`.
- Brain `persona_profiles` and `nudge_log` are keyed by `user_id`.

## 3. Gateway channel layer

```
channel adapter ──Inbound──► dispatch_service.dispatch() ──[Outbound]──► adapter / delivery
```

- `app/channels/base.py`: `Inbound`, `Outbound(text, actions, kind, by)`, `Action(label,
  intent?, entities, text?)`.
- `app/services/dispatch_service.py`: bot command → known user? → button action → image →
  pending multi-turn → intent → skill → (affirmative → ack) → LLM chat. Returns replies;
  knows nothing about transports. Pending sessions are keyed per user (per user+chat in groups).
- `app/services/delivery_service.py`: `deliver_to_chat`, `deliver_to_user` (all enabled
  bindings), `deliver_to_family` (family group, else every member). Every outbound message
  is stored first; its DB id is used for button callbacks.
- `POST /api/internal/push` `{user_id | family_id, message, kind, actions[], quick_replies[]}`
  returns 204, or 503 when no channel delivered (Brain then retries next minute).
- `GET /api/internal/traffic/{family_id}` counts inbound messages by `sender_user_id`
  (fixes the old +/no-+ phone mismatch that kept Observer Mode at 0).

### Telegram (`app/channels/telegram.py`)

- Long polling thread; `getUpdates` offset persisted in `gateway_state`; updates handled on
  a 4-worker pool, ordered per chat. Duplicate updates are not re-dispatched.
- Private chats: everything is for Hippo. Groups: only `/commands`, `@bot` mentions and
  replies to the bot; strangers are ignored silently. Group messages are still stored (for
  traffic) when Telegram delivers them (privacy mode off).
- Voice/audio → `getFile` → STT (`gpt-4o-mini-transcribe`) → dispatch; the reply quotes the
  transcript. Photos/image documents → OurCents receipt pipeline.
- `Outbound.actions` → inline keyboard, callback data `a:<message id>:<index>`; actions are
  stored on the message row so buttons survive restarts. Pressing one edits the original
  message ("› ✅ 完成") and executes the action's intent directly.
- httpx request logging is lowered to WARNING so the bot token never reaches the logs.

### Threads, reminders and the schedule

There is **no Reminder object**. A reminder is a Thread with a `trigger`
(`{type: none|once|recurring, fire_at, event_at, cron, ack_status, …}`); "remind me…" only
fills the trigger. `fire_at` = when Brain reminds, `event_at` = when the thing happens.

- "remind me to call John at 3pm" (add_reminder) → event_at = fire_at = 15:00.
- A note with an exact future time ("lunch with Anna at 12pm tomorrow", add_thread) →
  event_at 12:00, fire_at 30 min before (`note_event_time()` in `thread/routers/thread.py`,
  rules only). A time already past today, a day part without an hour, or a repeating time does not count.
- The **schedule** is not a table: it is the time view of the threads with a trigger
  (`thread/services/schedule.py`): active, not dismissed/expired, at `event_at` or `fire_at`,
  repeating ones expanded with croniter in the user's timezone. `GET /api/thread/schedule?days=7`
  (web Threads → Schedule) and Telegram get_schedule ("what's on tomorrow / this week",
  "这周有什么安排") use it. The web "Add to Schedule" saves a thread with a trigger.
- The old `reminders` table is migrated into threads and dropped at Thread's start (2026-12-01).
- Deleting a thread (web, Telegram "delete thread #N", admin clear) also deletes its links and
  tells Brain (`event_action: DELETE`, `entity_type: thread`); Brain removes its memory points in
  every mode, its weavings and its active-pool node (`brain/services/forget.py`). Brain also
  compares its memory with `GET /api/thread/hippo/thread-ids` 60 s after start and daily at 4:00.
- Telegram menu: /today /tomorrow /week /upcoming /spent /threads /find /help; schedule replies
  carry Today / Tomorrow / This week buttons.

### Brain reminders

`trigger_monitor` pushes `{user_id, message, kind: "reminder", actions: [✅ 完成 →
acknowledge_reminder{short_id}, ⏰ 10分钟后 → snooze_thread{short_id, 10}, ✖️ 忽略 →
dismiss_thread{short_id}]}`. Thread's `acknowledge_reminder` accepts an optional `short_id`
so a button confirms only its own reminder.
When `event_at` differs from `fire_at` the message is "Lunch with Anna — at 12:00 PM (in 30 min)".

## 4. Earshot — ears and mouth (Connect to Hippo)

Roles (decided 2026-11-24, refined 2026-11-29):

- **Hippo** is the brain (Thread, OurCents, Brain, intents, chat). It cannot talk by itself.
- **Earshot** (ears + mouth) and **Telegram** are the ways to talk to it. Earshot is a
  sub-project of Hippo that also runs on its own; long term the two are one system.
- Earshot's Settings has **Connect to Hippo (Hippo)**. When on, Earshot's **Conversation mode is the
  conversation with Hippo**: voice or typed, spoken or not, device or phone page — exactly as
  Earshot already does it. Captions never reach Hippo. When off, Earshot answers with its own
  models as before.

Rules:

1. With Connect to Hippo on, every Conversation question goes to Hippo and only Hippo's AI answers. When
   Hippo is unreachable Earshot says "I can't reach Hippo right now" (no Earshot fallback).
2. The speaker is always the device owner (voice identification later).
3. A reply goes back where the question came from. Pushes (reminders, nudges) always go to
   Telegram, and are also spoken on Earshot while a Conversation session with Connect to Hippo runs
   (the device reports `accepting_pushes`); otherwise Earshot's `send` raises
   `ChannelUnavailable`.
4. A question within 30 s after a spoken push carries `reply_to`, so "知道了" / "十分钟后再提醒" /
   "不用了" map onto that reminder's ✅ / ⏰ / ✖️ actions.
5. The socket stays open while Connect to Hippo is on (also between sessions); the device reports its
   state on it (mode, session, Local/Cloud switch, model, voice), which Hippo's web Settings shows.

Protocol (`app/api/earshot_routes.py`):

```
POST /api/channels/earshot/ask      X-Earshot-Key
  {device_id, text, lang?, reply_to?}  →  {reply, speak, by: intent|chat|command|action, actions}
WS   /api/channels/earshot/ws?device_id=…   X-Earshot-Key
  server → device  hello | say {id, text (speakable), display, kind, actions} | settings {answer_ai, at}
  device → server  ping | state {hippo, mode, state, accepting_pushes, answer_ai, answer_ai_at, mt_model,
                                 llm_ready, voice, …} | status {id, status: "spoken"}
```

Pairing: `/earshot` in a private Telegram chat (or the web admin) returns the `HIPPO_*` lines for
`~/.config/earshot/.env` (URL, device id, device key, and `HIPPO_LLM_KEY`); the device key is
stored hashed. Then turn on Connect to Hippo in Earshot.

Earshot side (`earshot/app/earshot_captions/`): `hippo.py` (`HippoClient`: ask, socket, state,
settings), `conversation.py` (`ConversationEngine(answerer=…)`, `announce()` for pushes),
`session.py` (setting `hippo`, `answer_ai_at`), `server.py` (`/v1/*` local AI), `static/index.html`
(the switch, "Conversation · 🧠 Hippo" with a connection dot).

## 5. AI: local or cloud, per feature

Every AI feature offers **local** (on this machine, private — preferred and the default) and
**cloud** (OpenAI). The registry is `services/gateway/app/services/ai_settings.py` (`FEATURES`);
**a new AI feature must be added there and read its choice from it.** Stored in
`gateway_state["ai_settings"]`; the other services read it from `GET /api/internal/ai-settings`
(cached 10 s) through `shared/local_ai.py`.

| feature | local | cloud |
|---|---|---|
| `chat` — understanding + answers, Telegram and Earshot | Earshot's Qwen (llama.cpp) | gpt-4o-mini |
| `stt` — Telegram voice | Earshot's recognizer (sherpa-onnx zipformer zh/en) | gpt-4o-mini-transcribe |
| `vision` — receipts | OCR (RapidOCR) + rules + Earshot's Qwen | OpenAI gpt-5.6-terra |
| `receipt_check` — switch, default Off | Off: unsure receipts are only marked | On: unsure receipts go to gpt-5.6-terra |
| `embedding` — memory | multilingual MiniLM-L12 int8 in Brain (384 d) | text-embedding-3-small (1536 d) |

**Rules first, the model only for the gap** — the pattern of every local feature, because the
small model is slow (~9 s a sentence) and unreliable with numbers:

- Reminder times: `thread/services/parser.py` computes "两分钟后", "明天早上9点", "每周一早上8点",
  "下周五下午两点" …; the model only handles what the rules do not cover.
- Receipts (`ourcents/services/ai/providers/local_provider.py`): OCR lines (boxes on one row are
  joined); rules read total (实付/TOTAL, never 小计/优惠/TAX), date, currency, merchant (known
  stores get a clean name and a category), priced lines and item categories by keyword. Only
  items the rules cannot place go to Qwen, by number, answer = categories only. Typical receipt
  1–4 s. Totals and dates always come from the rules. Qwen unavailable → the rule result alone.
  The rules mark what they are unsure of (`doubts`: store not known, no TOTAL line, no date);
  on 25 hand-checked receipts every wrong reading was marked (10/25 marked). Unsure receipts are
  checked by gpt-5.6-terra only with the `receipt_check` switch On or when a person asks on the
  Receipts page; settings unknown → local. Bulk uploads go to `receipt_queue` and are read one at a
  time (OURCENTS_QUEUE_READER=1); while Earshot is in use (`/api/state` running/paused/loading or
  web_conv) reading waits, and Telegram receipt photos are queued too.
- Speech: Earshot decodes the file (PyAV) and runs it through the recognizer the captions use,
  on its own stream (`POST /v1/audio/transcriptions`); ~1.3 s for a 3 s voice note.
- Memory: Brain embeds in-process (onnxruntime, ~400 MB, loaded on first use). Chosen over
  bge-small-zh on 10 thread × 10 expense pairs (2026-11-30): MiniLM puts the right expense first
  9/10 like OpenAI (bge-small-zh 5/10) and handles English next to Chinese. Weaving threshold
  local 0.40 (4/10 related, 0/90 unrelated), cloud 0.44 (3/10, 0/90).

Local and cloud vectors cannot be compared: Qdrant has one set of collections per mode
(`threads_all`, `ourcents_expenses` = cloud, as before; `…_local` = local). After a switch Brain
re-indexes the stored memory into the new mode's collections from the stored text, in the
background, once per process.

Local endpoints on Earshot (`server.py`, only from the machine itself,
`Authorization: Bearer EARSHOT_LLM_KEY` = `HIPPO_LLM_KEY` on the Earshot side):

```
GET  /v1/health                → {llm_ready, asr_ready, model, state}
POST /v1/chat/completions      OpenAI-compatible subset; JSON mode
POST /v1/audio/transcriptions  multipart "file" (any audio) → {text}
```

- `chat` is the same setting as Earshot's Local/Cloud switch, synced over the socket both ways;
  the newer change wins (`at`). The Jetson cannot hold a second LLM, so Hippo shares the model
  Earshot already loaded (context 4096).
- Gateway: `app/services/ai_client.py`, `stt_service.py`; Thread, OurCents, Brain:
  `shared/local_ai.py`. JSON answers: the schema goes into the prompt and llama.cpp's JSON mode
  is on.
- If local is chosen and Earshot does not answer, Hippo starts it (`earshot_launcher.py`:
  `systemctl --user start` the first enabled unit of `EARSHOT_UNITS`, waits for the model);
  other services ask the gateway (`POST /api/internal/ai/ensure-local`). Still unavailable →
  "The local AI model is not available right now" — never a silent switch to the cloud.
- Small-model quality: Qwen 2.5 1.5B classifies most intents but makes mistakes; 3B
  (Earshot Settings → translation model) is better if memory allows.

## Later

- Telegram voice in → Hippo replies with a TTS voice note (today the reply is text).
- Voice identification of the Earshot speaker.

## 6. Multiple bots — assessment

One bot is enough: private chats scale to any number of family members, and a family group
covers shared conversations. Several bots add nothing for one household, and Telegram bots
cannot see each other's messages, so bots cannot talk to each other in a group. Conversations
store the channel, so a second bot could be added later as another adapter if ever needed.

## 7. Operations

- Starts at boot: systemd user units `deploy/systemd/hippo-{gateway,ourcents,thread,brain}.service`
  grouped by `hippo.target` (installed by `scripts/install-autostart.sh`; linger on). They start after
  `earshot-headless.service` — Earshot loads its model onto the GPU first. No `--reload` in production;
  `Restart=on-failure`; output to `.logs/<service>.log` (read by the web Logs page).
- `start.sh` / `stop.sh` / `status.sh` drive the units when installed (status shows health, memory
  per service, Telegram bot and Earshot devices).
- Memory budget (measured 2026-11-30, MemTotal 7.4 GB shared CPU/GPU):

  | part | memory |
  |---|---|
  | Earshot (Qwen 1.5B on the GPU, ASR, Kokoro) | ≈ 1.9 GB RSS + model |
  | Hippo, 4 services, steady | ≈ 330 MB (gateway 80, ourcents 50, thread 80, brain 120) |
  | + local embedding model while in use (Brain) | + ≈ 400 MB |
  | + local OCR while in use (OurCents) | + ≈ 250 MB |
  | Free with everything running, Hippo steady | ≈ 1.7 GB |

  The two local models leave memory after `HIPPO_MODEL_IDLE_S` without use (default 600 s,
  `shared/idle_model.py`; measured: Brain 492 → 92 MB, OurCents 354 → 105 MB). Earshot's Qwen 3B
  (+≈ 0.9 GB) would leave too little room for Hippo's peak.
- `.env`: `TELEGRAM_BOT_TOKEN`, `EARSHOT_ENABLED`, `HIPPO_PUBLIC_URL` (shown in pairing).
- Tests: `make test`; end-to-end `scripts/tg-sim/sim.py` (fake Telegram, real services on
  18000–18003, throw-away data).
