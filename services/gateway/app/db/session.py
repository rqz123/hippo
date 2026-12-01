from sqlmodel import Session, SQLModel, create_engine

from app.core.config import get_settings
from app.models.account import (  # noqa: F401 — registers tables
    HippoFamily,
    HippoUser,
    ChannelBinding,
    EarshotDevice,
    InviteToken,
    TelegramGroup,
)
from app.models.auth import AdminUser  # noqa: F401
from app.models.chat import Conversation, GatewayState, Message  # noqa: F401


settings = get_settings()
connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, echo=False, connect_args=connect_args)


def init_db() -> None:
    SQLModel.metadata.create_all(engine)


def get_session():
    with Session(engine) as session:
        yield session


def new_session() -> Session:
    """Session for background threads (Telegram poller, onboarding timers, ...)."""
    return Session(engine)
