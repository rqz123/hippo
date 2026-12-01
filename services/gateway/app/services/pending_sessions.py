"""
In-memory store for pending multi-turn conversation sessions.

When a downstream service returns INSUFFICIENT_DATA, the dispatch layer
saves the partial intent + entities here so the next message from the
same user (in the same chat) can be treated as a follow-up rather than a new request.

Design decisions:
- Storage: module-level dict (session key → PendingSession). Lost on restart,
  which is acceptable — a restart is equivalent to a timeout.
- Timeout: 5 minutes. Stale entries are evicted lazily on next access.
- Max retries: 2 follow-up attempts per pending session to avoid loops.
- Cancel: detected by keyword match before intent detection.
"""

from dataclasses import dataclass, field
import re
from datetime import datetime, timezone, timedelta
from typing import Optional

TIMEOUT_SECONDS = 300   # 5 minutes
MAX_RETRIES = 2         # max follow-up rounds before giving up

# Cancel / abandon keywords (Unicode escapes keep the source ASCII-clean)
# \u53d6\u6d88=cancel, \u7b97\u4e86=forget-it, \u4e0d\u8981\u4e86=never-mind,
# \u6ca1\u4e8b=nothing, \u4e0d\u7528\u4e86=no-need
_CANCEL_KW = [
    '\u53d6\u6d88',
    '\u7b97\u4e86',
    '\u4e0d\u8981\u4e86',
    '\u6ca1\u4e8b',
    '\u4e0d\u7528\u4e86',
    'cancel',
    'nevermind',
    'never mind',
    'stop',
]


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PendingSession:
    intent: str
    entities: dict
    service: dict               # full service dict from ServiceRegistry
    expires_at: datetime = field(
        default_factory=lambda: _now() + timedelta(seconds=TIMEOUT_SECONDS)
    )
    retries: int = 0

    def is_expired(self) -> bool:
        return _now() > self.expires_at


# session key (user id, or user@chat for groups) → PendingSession
_store: dict[str, PendingSession] = {}


def get(key: str) -> Optional[PendingSession]:
    """Return the pending session for key, or None if absent/expired."""
    s = _store.get(key)
    if s is None:
        return None
    if s.is_expired():
        del _store[key]
        return None
    return s


def save(key: str, intent: str, entities: dict, service: dict) -> PendingSession:
    """Create or overwrite the pending session for key."""
    s = PendingSession(intent=intent, entities=dict(entities), service=service)
    _store[key] = s
    return s


def clear(key: str) -> None:
    """Remove the pending session for key (if any)."""
    _store.pop(key, None)


def is_cancel(text: str) -> bool:
    """Return True if the message is a cancel signal ("取消", "cancel it", "算了吧") — not
    merely a message containing the word ("remind me to review_cancel_alpha")."""
    t = re.sub(r"[\s,.!?，。！？~…]+", " ", text.lower()).strip()
    if t in _CANCEL_KW:
        return True
    return len(t) <= 12 and any(re.match(rf"{re.escape(kw)}(?![a-z_])", t) for kw in _CANCEL_KW)
