import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from aiogram import BaseMiddleware
from aiogram.types import Update, User as TelegramUser

from app.clients.off_client import OpenFoodFactsClient
from app.clients.vlm_client import VLMClient
from app.config import Settings
from app.db.models import User
from app.db.repositories import CacheRepository, MealRepository, UserRepository
from app.db.session import Database
from app.logging_config import get_logger
from app.services.analyzer import AnalyzerService
from app.services.diary import DiaryService
from app.services.image_processor import ImageProcessor


@dataclass
class AppContext:
    settings: Settings
    database: Database
    image_processor: ImageProcessor = field(default_factory=ImageProcessor)
    http_client: httpx.AsyncClient | None = None
    vlm_client: VLMClient | None = None
    off_client: OpenFoodFactsClient | None = None

    def require_clients(self) -> tuple[VLMClient, OpenFoodFactsClient]:
        if self.vlm_client is None or self.off_client is None:
            raise RuntimeError("External API clients are not initialized")
        return self.vlm_client, self.off_client


def extract_telegram_user(update: Update) -> TelegramUser | None:
    event = update.event
    return getattr(event, "from_user", None)


class LoggingMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self._logger = get_logger("app.updates")

    async def __call__(
        self,
        handler: Callable[[Update, dict[str, Any]], Awaitable[Any]],
        event: Update,
        data: dict[str, Any],
    ) -> Any:
        started = time.perf_counter()
        update_type = event.event_type
        user = extract_telegram_user(event)
        user_id = user.id if user is not None else None
        self._logger.debug(
            "Update received: id=%s type=%s user=%s", event.update_id, update_type, user_id
        )
        try:
            result = await handler(event, data)
        except Exception:
            self._logger.exception(
                "Update failed: id=%s type=%s user=%s",
                event.update_id,
                update_type,
                user_id,
            )
            raise
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self._logger.info(
            "Update processed: id=%s type=%s user=%s in %.1f ms",
            event.update_id,
            update_type,
            user_id,
            elapsed_ms,
        )
        return result


class DbSessionMiddleware(BaseMiddleware):
    def __init__(self, context: AppContext) -> None:
        self._context = context
        self._logger = get_logger("app.middleware")

    async def __call__(
        self,
        handler: Callable[[Update, dict[str, Any]], Awaitable[Any]],
        event: Update,
        data: dict[str, Any],
    ) -> Any:
        context = self._context
        settings = context.settings
        vlm_client, off_client = context.require_clients()
        telegram_user = data.get("event_from_user") or extract_telegram_user(event)

        async with context.database.session() as session:
            user_repo = UserRepository(session)
            meal_repo = MealRepository(session)
            cache_repo = CacheRepository(session)

            db_user: User | None = None
            if telegram_user is not None:
                db_user = await user_repo.get_by_telegram_id(telegram_user.id)

            analyzer = AnalyzerService(
                vlm_client=vlm_client,
                off_client=off_client,
                image_processor=context.image_processor,
                cache=cache_repo,
                cache_ttl_days=settings.cache_ttl_days,
            )
            diary = DiaryService(meal_repo)

            data["settings"] = settings
            data["session"] = session
            data["user"] = db_user
            data["user_repo"] = user_repo
            data["meal_repo"] = meal_repo
            data["cache_repo"] = cache_repo
            data["analyzer"] = analyzer
            data["diary"] = diary

            return await handler(event, data)
