from typing import Optional, Literal
from pydantic import BaseModel


class ParseRequest(BaseModel):
    input: str
    timezone: str


class ParsedReminder(BaseModel):
    title: str
    body: Optional[str] = None
    type: Literal["once", "recurring", "event"]
    fireAt: Optional[str] = None
    cronExpression: Optional[str] = None
    timezone: str


class ParseResponse(BaseModel):
    reminder: ParsedReminder
    confidence: float
    rawInterpretation: str


# ── Thread models ─────────────────────────────────────────────────────

class ThreadCreate(BaseModel):
    content: str
    title: Optional[str] = None
    category: Optional[str] = "life"       # pro | life | emo | routine
    tags: Optional[list[str]] = None
    triggerSource: Optional[str] = None
    trigger: Optional[dict] = None          # set by add_reminder; None for plain add_thread
    source: Optional[str] = "web"
    priority: Optional[str] = None
    acl: Optional[dict] = None             # {tier, created_by, visible_to}; auto-filled if omitted


class ThreadOut(BaseModel):
    id: str
    shortId: Optional[int] = None
    title: Optional[str] = None
    content: str
    category: Optional[str] = None
    tags: Optional[list[str]] = None
    entities: Optional[dict] = None
    relatedIds: Optional[list[int]] = None
    triggerSource: Optional[str] = None
    trigger: Optional[dict] = None          # {type, fire_at, cron, location, ack_status, ack_timeout_at}
    snoozeCount: Optional[int] = 0
    source: Optional[str] = None
    priority: Optional[str] = None
    status: str
    acl: Optional[dict] = None             # {tier, created_by, visible_to}
    createdAt: str
    updatedAt: str


class ThreadUpdate(BaseModel):
    status: Literal["active", "sleeping", "archived"]


class ThreadEdit(BaseModel):
    """A correction made by a person (web): any field left out stays as it is."""
    title: Optional[str] = None
    content: Optional[str] = None
    people: Optional[list[str]] = None


