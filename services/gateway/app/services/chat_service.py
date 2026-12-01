"""
LLM conversational fallback for Hippo.

Called by dispatch_service when intent detection finds nothing. Context-aware (last
10 messages of the conversation) and knows Hippo's built-in skills. Replies for the
Earshot voice channel are shaped for speech.
"""

import logging

logger = logging.getLogger("hippo.chat")

_HIPPO_SYSTEM_PROMPT = """\
You are Hippo, a family AI butler. People reach you through a Telegram bot and a \
voice device in the home (Earshot).
You are helpful, friendly, and concise (keep replies under ~150 words unless a \
longer answer is genuinely needed).

You have three built-in capabilities that you can route users to:
1. Expense & receipt tracking — users say things like "I spent $20 on lunch" or \
send a photo of a receipt.
2. Reminders — users say things like "Remind me to take medicine at 9pm" \
or "明天早上8点提醒我开会".
3. Personal threads (also called notes — the two words are interchangeable) — users say \
things like "Thread: dentist appointment is next Tuesday", "Note: dentist...", \
or "记一下 明天买降压药".

For general questions, small talk, stories, advice, or anything outside those three \
areas, respond naturally as a helpful assistant. You cannot browse the web or check \
live information (weather, news, prices); say so briefly if asked.

When a user seems to want one of your built-in features but hasn't phrased it clearly, \
gently guide them with a short example. Do NOT say you "can't" do general conversation.

Respond in the same language the user writes in (Chinese or English).\
"""

_VOICE_STYLE = """

This reply will be spoken aloud by a speaker in the room. Use 1–3 short spoken \
sentences, no markdown, no lists, no emoji, no URLs. Write numbers and times the way \
people say them.\
"""

_FALLBACK = (
    "Sorry, I didn't understand that. I can help with expenses, reminders, or notes/threads — "
    'try saying something like "Spent $20 on lunch", "Remind me at 9am", or "Note: bought medicine".'
)


def llm_chat_reply(session, conversation_id, settings, voice: bool = False, current_text: str | None = None) -> str:
    """Generate a reply (local Qwen or cloud, per the AI setting) with conversation history."""
    from app.services import ai_client

    if not settings.chat_api_key and ai_client.mode("chat") != "local":
        return _FALLBACK

    try:
        from app.repositories.chat_repository import recent_messages

        system = _HIPPO_SYSTEM_PROMPT + (_VOICE_STYLE if voice else "")
        openai_messages = [{"role": "system", "content": system}]
        # Local: a short history — Earshot's model is shared with live captions and a long
        # prompt is slower and more likely to break its KV cache on this Jetson.
        keep = 4 if ai_client.mode("chat") == "local" else 10
        history = recent_messages(session, conversation_id, keep) if conversation_id else []
        for m in history:
            content = m.transcript or m.body or ""
            if content:
                openai_messages.append({"role": "user" if m.direction == "inbound" else "assistant",
                                        "content": content})
        if current_text and (len(openai_messages) == 1 or openai_messages[-1]["content"] != current_text):
            openai_messages.append({"role": "user", "content": current_text})

        reply = ai_client.chat(openai_messages, max_tokens=200 if voice else 300, temperature=0.5,
                               timeout=15.0).strip()
        logger.info("LLM chat reply for conversation=%s: %r", conversation_id, reply[:80])
        return reply or _FALLBACK

    except ai_client.LocalUnavailable:
        return ai_client.LOCAL_UNAVAILABLE
    except Exception as exc:
        logger.warning("LLM chat reply failed, using fallback: %s", exc)
        return _FALLBACK
