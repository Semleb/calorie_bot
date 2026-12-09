from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    bot_token: str = Field(default="", alias="BOT_TOKEN")
    vlm_base_url: str = Field(default="https://openrouter.ai/api/v1", alias="VLM_BASE_URL")
    vlm_api_key: str = Field(default="", alias="VLM_API_KEY")
    vlm_model: str = Field(default="google/gemini-2.5-flash", alias="VLM_MODEL")
    database_url: str = Field(
        default="sqlite+aiosqlite:///./calorie_bot.db", alias="DATABASE_URL"
    )
    http_connect_timeout: float = Field(default=5.0, alias="HTTP_CONNECT_TIMEOUT")
    http_read_timeout: float = Field(default=25.0, alias="HTTP_READ_TIMEOUT")
    http_max_retries: int = Field(default=3, alias="HTTP_MAX_RETRIES")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    cache_ttl_days: int = Field(default=7, alias="CACHE_TTL_DAYS")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
