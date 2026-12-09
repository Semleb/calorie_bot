import asyncio
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from app.bot.handlers import setup_routers
from app.bot.middlewares import AppContext, DbSessionMiddleware, LoggingMiddleware
from app.clients.off_client import OpenFoodFactsClient
from app.clients.vlm_client import VLMClient
from app.config import get_settings
from app.db.session import Database
from app.logging_config import get_logger, setup_logging
from app.services.image_processor import ImageProcessor

logger = get_logger("app.main")

BOT_COMMANDS: tuple[BotCommand, ...] = (
    BotCommand(command="start", description="Запуск и анкета"),
    BotCommand(command="help", description="Помощь по боту"),
    BotCommand(command="profile", description="Профиль и нормы"),
    BotCommand(command="today", description="Сводка за сегодня"),
    BotCommand(command="week", description="Сводка за 7 дней"),
    BotCommand(
        command="barcode",
        description="Продукты по штрихкодам (Open Food Facts)",
    ),
)


async def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)

    if not settings.bot_token:
        raise RuntimeError(
            "BOT_TOKEN is not configured. Copy .env.example to .env and set BOT_TOKEN."
        )

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    database = Database(settings.database_url)
    context = AppContext(
        settings=settings,
        database=database,
        image_processor=ImageProcessor(),
    )

    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(LoggingMiddleware())
    dp.update.outer_middleware(DbSessionMiddleware(context))
    dp.include_router(setup_routers())

    async def on_startup(bot: Bot) -> None:
        await context.database.init_models()
        context.http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=settings.http_connect_timeout,
                read=settings.http_read_timeout,
                write=settings.http_read_timeout,
                pool=settings.http_connect_timeout,
            ),
            limits=httpx.Limits(
                max_connections=100,
                max_keepalive_connections=20,
                keepalive_expiry=30.0,
            ),
        )
        context.vlm_client = VLMClient(
            http_client=context.http_client,
            base_url=settings.vlm_base_url,
            api_key=settings.vlm_api_key,
            model=settings.vlm_model,
            max_retries=settings.http_max_retries,
        )
        context.off_client = OpenFoodFactsClient(
            http_client=context.http_client,
            max_retries=settings.http_max_retries,
        )
        await bot.set_my_commands(list(BOT_COMMANDS))
        logger.info(
            "Bot started: model=%s, database=%s",
            settings.vlm_model,
            settings.database_url,
        )

    async def on_shutdown(bot: Bot) -> None:
        if context.http_client is not None:
            await context.http_client.aclose()
            context.http_client = None
        await context.database.dispose()
        logger.info("Bot stopped")

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
