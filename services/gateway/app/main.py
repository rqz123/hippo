from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.account_routes import hippo_router
from app.api.earshot_routes import earshot_router
from app.api.routes import auth_router, channel_router, conversation_router, internal_router
from app.channels.earshot import EarshotChannel
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.seed import seed_data
from app.db.session import init_db
from app.services import delivery_service
from app.services.media_service import ensure_media_dir


configure_logging()
logger = logging.getLogger("hippo.app")


def start_channels() -> list:
    """Register channel adapters; returns the ones that need stopping on shutdown."""
    settings = get_settings()
    started = []
    if settings.earshot_enabled:
        delivery_service.register_channel(EarshotChannel())
    if settings.telegram_bot_token:
        from app.channels.telegram import TelegramChannel
        tg = TelegramChannel(settings.telegram_bot_token, settings.telegram_api_base, settings.telegram_poll_timeout)
        delivery_service.register_channel(tg)
        tg.start()
        started.append(tg)
    else:
        logger.warning("TELEGRAM_BOT_TOKEN not set — Telegram channel disabled")
    return started


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting Hippo gateway")
    init_db()
    seed_data()
    ensure_media_dir()
    started = start_channels() if os.environ.get("HIPPO_DISABLE_CHANNELS") != "1" else []
    logger.info("Hippo gateway startup complete")
    yield
    for ch in started:
        ch.stop()
    logger.info("Stopping Hippo gateway")


settings = get_settings()
app = FastAPI(title=settings.app_name, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin, settings.frontend_origin_alt],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def healthcheck() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(hippo_router)
app.include_router(earshot_router)
app.include_router(auth_router, prefix="/api")
app.include_router(conversation_router, prefix="/api")
app.include_router(internal_router, prefix="/api")
app.include_router(channel_router, prefix="/api")

# Serve the built React admin (web/dist at the repo root)
_DIST_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "..", "web", "dist")
if os.path.isdir(os.path.join(_DIST_DIR, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(_DIST_DIR, "assets")), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa():
        return FileResponse(os.path.join(_DIST_DIR, "index.html"))
