from aiogram import Router

from app.bot.handlers.fallback import error_handler
from app.bot.handlers.fallback import router as fallback_router
from app.bot.handlers.meal import router as meal_router
from app.bot.handlers.start import router as start_router
from app.bot.handlers.stats import router as stats_router


def setup_routers() -> Router:
    root = Router(name="root")
    root.include_router(start_router)
    root.include_router(stats_router)
    root.include_router(meal_router)
    root.include_router(fallback_router)
    root.errors.register(error_handler)
    return root


__all__ = [
    "error_handler",
    "fallback_router",
    "meal_router",
    "setup_routers",
    "start_router",
    "stats_router",
]
