# Hippo - Shared Dev/Test Status

STATUS: fixed_pending_retest
LAST_UPDATED: 2026-11-30 PST
MILESTONE: Hippo v0.4 — every AI feature local or cloud, rules first
BRANCH: main (uncommitted; Earshot repo also uncommitted)

## CURRENT_TASK
Richard 2026-11-30: "按 reminder 的方式" change every other feature so it shares Earshot's local
model (or the cloud). Pattern: rules first, the small model only for what rules cannot do.
Architecture: Hippo = brain; Earshot = ears + mouth (voice stream, a little text);
Telegram = images, text, voice clips. Design: doc/Hippo_Architecture_v0.4.md §5.

## CLAUDE_DEV_OUTPUT
AI features, all local (default) or cloud — registry gateway app/services/ai_settings.py:
- stt: Earshot's recognizer. Earshot server.py new POST /v1/audio/transcriptions (PyAV decode,
  own sherpa stream); /v1/health adds asr_ready. Gateway stt_service.py local path; Telegram
  replies "The local AI model is not available right now" instead of "没听清" when local is down.
- vision: ourcents services/ai/providers/local_provider.py = RapidOCR + rules (total, date,
  currency, known stores, item categories by keyword) + Qwen only for unknown items' categories.
  services/ai/__init__.py picks local/cloud per receipt. 1–4 s per receipt (was ~20 s model-only).
- embedding: brain embedding_service.py = multilingual MiniLM-L12 int8 (onnxruntime, ~400 MB);
  bge-small-zh tried and rejected (5/10 vs 9/10 right-first). Qdrant collections per mode
  (…_local), background re-index after a switch; weaving threshold local 0.40 / cloud 0.44.
- shared/local_ai.py: AI setting + Earshot calls for Thread, OurCents, Brain (thread ai_client uses it).
  brain/main.py now puts the repo root on sys.path (shared was not importable there).

Rules first for understanding (found by tg-sim --ai local, 62 → 78/78):
- gateway intent_service: keywords first, model only when none match; model answer checked
  against the words (reminder needs a reminder word, expense needs a number and a spend word,
  schedule needs schedule words); entities typed (amount '8k' → 8000.0); add_reminder carries
  the whole message as entities.text; English balance questions; cancel reminder by name.
- thread parser: English times (tomorrow at 8am, 7:30am, every Monday at 8am, June 15th at
  3pm, noon; DST-correct), 今晚/明早/tonight without an hour → 20:00 / 08:00; add_reminder
  parses the original message. add_thread: one model call instead of two.
- dispatch: skill timeout 60 s while AI is local; yes/no/amount answers stay with the pending
  question; is_cancel only for a message that IS a cancel ("review_cancel_alpha" is not).
- ourcents: amount entities coerced to numbers (was "Failed to save" on '20').
- tg-sim: --ai local|cloud sets all four features (local uses the real Earshot).

UI English only (Richard 2026-11-30: program/UI text English; Chinese only in our conversation):
web Settings page, AI setting labels, bot help/invite/welcome/errors, onboarding script (now "I'm Hippo"),
reminder buttons (✅ Done / ⏰ In 10 min / ✖️ Dismiss), OurCents balance text, LOCAL_UNAVAILABLE, Earshot
"Connect to Hippo" (was 接入大脑) + its toast, fallback, language button, voice test text. Chinese kept only
where it recognises Chinese input (intent keywords, time/receipt rules, wake word, short answers).
Web nav: Admin Panel moved under Settings → "Family & Users" (/settings/family; /admin redirects);
Settings page is now "Channels & AI" (/settings). Sidebar opens the group of the current page.

Autostart + memory: systemd user units deploy/systemd/ (hippo.target, 4 services, no --reload,
Restart=on-failure, after earshot-headless), scripts/install-autostart.sh (installed, enabled);
start/stop/status.sh drive the units; status.sh shows memory per service. Hippo ≈ 330 MB steady
(was ≈ 490 MB with --reload). shared/idle_model.py frees local OCR / embeddings after
HIPPO_MODEL_IDLE_S (600 s): Brain 492 → 92 MB, OurCents 354 → 105 MB. kill -9 → restarted in 5 s.
doc/history removed.

## TEST RESULTS (Claude, 2026-11-30)
- tg-sim --ai local: 78/78. tg-sim --ai cloud: 78/78.
- gateway pytest: 98 passed (new: test_intent_rules.py, STT local tests, every feature offers local+cloud).
- thread pytest: new test_parser_rules.py 6 passed; the 7 old stale failures unchanged.
- ourcents pytest: new test_local_receipt.py 3 passed; old stale failures down to 1 (balance test passes with English text).
- Real Earshot: local STT of a Chinese voice note exact in 1.3 s; three test receipts read
  correctly (totals, dates, 实付 not 小计/优惠); Brain re-index + local weaving checked in memory.

## FOR CODEX
Real-device checks: send a Telegram voice note and a receipt photo with Settings → AI all local;
stop Earshot, then send a voice note (expect Hippo to start Earshot, or "The local AI model is not available right now").
Old stale tests in thread (7) / ourcents (2) still need Richard's decision (fix or delete).
