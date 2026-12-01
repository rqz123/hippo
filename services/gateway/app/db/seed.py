from sqlmodel import Session, select

from app.core.config import get_settings
from app.core.security import get_password_hash
from app.db.session import engine
from app.models.auth import AdminUser


def seed_data() -> None:
    """Create the web admin login on first start."""
    settings = get_settings()
    with Session(engine) as session:
        if session.exec(select(AdminUser)).first() is None:
            session.add(
                AdminUser(
                    username=settings.admin_username,
                    password_hash=get_password_hash(settings.admin_password),
                )
            )
            session.commit()
