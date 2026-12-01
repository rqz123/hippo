"""Parameterized Onboarding service.

Sends the 4-step cold-start script immediately (T+0), then schedules
follow-up prompts at T+1h and T+8h via threading.Timer (no extra deps).
"""
import logging
import threading
import time

from sqlmodel import Session

from app.db.session import engine

logger = logging.getLogger("hippo.onboarding")

# Seconds between consecutive onboarding steps for a natural feel
_STEP_GAP = 2

_STEP1 = """\
Hi {user_name} 👋 I'm Hippo.
{admin_name} set me up here and says you direct a lot of your family's life —
but even a director needs someone to keep an eye on things, right?

I'm not here to nag you. I just help tie loose threads together.
Whether it's a passing thought or something to remember, just tell me.

Would you like me to talk like a friend who gets how you feel,
or keep it short and to the point?"""

_STEP2 = """\
When something keeps sitting untouched,
would you rather I break it into small steps,
or find you a little reward to keep you going?"""

_STEP3 = """\
Is there a place you've wanted to go lately, or a movie you'd like to see?
One or two is plenty.
Next time you're low on energy, I'll have a reason to cheer you up 😊"""

_STEP4 = """\
One more thing, to be clear:
what you tell me is yours alone — {admin_name} can't see your private threads.
If you'd like me to talk less, just say so.

You're in charge here; I'm just the thread that ties things together 🪡"""

_T1H = """\
{user_name}, try sending me something that's been sitting on your list —
anything at all, even a single sentence.
I'll put it on your map right away 🗺️"""

_T8H = """\
I quietly did something just now 🪡
A few of the threads you sent me seem to be connected.
Next time you drop by, I'll tell you about it."""


def _send_proactive(user_id: str, body: str) -> None:
    """Send an onboarding message to the user's text channels (not spoken on Earshot)."""
    from app.channels.base import Outbound
    from app.services.delivery_service import deliver_to_user

    try:
        with Session(engine) as session:
            deliver_to_user(session, user_id, Outbound(body, kind="system", by="system"), exclude=("earshot",))
    except Exception as exc:
        logger.error("Onboarding proactive send failed for %s: %s", user_id, exc)


def _send_steps(
    user_id: str,
    user_name: str,
    admin_name: str,
    weaving_hook_id: str | None,
) -> None:
    """Send the 4 cold-start steps synchronously with small gaps.

    Entry Hook (if present) is appended immediately after Step 1 per PRD 8.2 (end of T+0).
    """
    steps = [
        _STEP1.format(user_name=user_name, admin_name=admin_name),
        _STEP2,
        _STEP3,
        _STEP4.format(admin_name=admin_name),
    ]
    for i, step in enumerate(steps):
        _send_proactive(user_id, step)
        time.sleep(_STEP_GAP)
        if i == 0 and weaving_hook_id:
            _send_entry_hook(user_id, admin_name, weaving_hook_id)
            time.sleep(_STEP_GAP)


def _send_entry_hook(user_id: str, admin_name: str, weaving_hook_id: str) -> None:
    """Fetch the Entry Hook Weaving from Brain and deliver it after Step 1."""
    try:
        from app.core.config import get_settings
        import httpx

        settings = get_settings()
        resp = httpx.get(
            f"{settings.brain_url}/api/brain/weavings/by_id/{weaving_hook_id}",
            headers={"X-API-Key": settings.brain_api_key},
            timeout=10.0,
        )
        if resp.is_error:
            logger.warning("Entry hook fetch failed: %s", resp.text)
            return
        weaving = resp.json()
        summary = weaving.get("summary") or weaving.get("content") or ""
        if summary:
            hook_msg = f"{admin_name} wanted you to see this first…\n\n{summary} 🪡"
            _send_proactive(user_id, hook_msg)
    except Exception as exc:
        logger.error("Entry hook send failed for %s: %s", user_id, exc)


def _schedule(delay_seconds: float, fn, *args) -> None:
    t = threading.Timer(delay_seconds, fn, args=args)
    t.daemon = True
    t.start()


def run_onboarding(
    user_id: str,
    user_name: str,
    admin_name: str,
    weaving_hook_id: str | None = None,
) -> None:
    """Entry point called from a background thread after invite acceptance.

    Sends Steps 1–4 immediately, then schedules T+1h and T+8h follow-ups.
    """
    logger.info("Starting onboarding for %s (%s)", user_name, user_id)

    # T+0: cold-start script
    _send_steps(user_id, user_name, admin_name, weaving_hook_id)

    t1h_msg = _T1H.format(user_name=user_name)
    t8h_msg = _T8H

    _schedule(3600, _send_proactive, user_id, t1h_msg)   # T+1h
    _schedule(28800, _send_proactive, user_id, t8h_msg)  # T+8h

    logger.info("Onboarding steps sent for %s; T+1h and T+8h scheduled", user_name)
