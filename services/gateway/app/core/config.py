from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Hippo"
    environment: str = "development"
    secret_key: str = "change-me"
    access_token_expire_minutes: int = 720
    admin_username: str = "admin"
    admin_password: str = "admin123"
    database_url: str = "sqlite:///./hippo.db"
    frontend_origin: str = "http://localhost:5173"
    frontend_origin_alt: str = "http://127.0.0.1:5173"

    # ── Channels ──────────────────────────────────────────────────
    telegram_bot_token: str = ""            # from @BotFather; empty = Telegram disabled
    telegram_api_base: str = "https://api.telegram.org"
    telegram_poll_timeout: int = 30         # long-poll seconds
    earshot_enabled: bool = True
    # Earshot on this machine is also Hippo's local AI (its loaded Qwen): /v1/chat/completions
    earshot_url: str = "http://127.0.0.1:8080"
    earshot_llm_key: str = ""               # same value as HIPPO_LLM_KEY in ~/.config/earshot/.env
    earshot_units: str = "earshot-headless.service,earshot.service"  # systemd --user units, first enabled one is started
    local_ai_start_timeout: int = 120       # seconds to wait for Earshot + its model when local AI is needed

    # ── Speech ────────────────────────────────────────────────────
    stt_provider: str = "openai"            # disabled | mock | openai
    openai_api_key: str = ""                # shared fallback (OPENAI_API_KEY)
    stt_openai_api_key: str = ""
    stt_openai_model: str = "gpt-4o-mini-transcribe"
    tts_provider: str = "disabled"
    tts_openai_api_key: str = ""
    tts_openai_model: str = "gpt-4o-mini-tts"
    tts_openai_voice: str = "alloy"
    tts_audio_format: str = "mp3"

    # ── Dispatch / downstream services ───────────────────────────
    dispatch_enabled: bool = True
    ourcents_api_key: str = ""
    thread_api_key: str = ""
    hippo_internal_key: str = ""
    intent_openai_api_key: str = ""
    intent_openai_model: str = "gpt-4o-mini"
    brain_url: str = "http://localhost:8003"
    brain_api_key: str = ""

    model_config = SettingsConfigDict(
        # Try root monorepo .env first, then local .env for overrides
        env_file=("../../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def chat_api_key(self) -> str:
        return self.intent_openai_api_key or self.openai_api_key


@lru_cache
def get_settings() -> Settings:
    return Settings()
