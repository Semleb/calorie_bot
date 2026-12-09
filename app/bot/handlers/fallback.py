from aiogram import Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ErrorEvent, Message

from app.bot.states import OnboardingStates
from app.clients.exceptions import ExternalAPIError
from app.logging_config import get_logger

router = Router(name="fallback")
logger = get_logger("app.errors")

UNSUPPORTED_TEXT = (
    "🤖 Я понимаю фото блюда, текстовое описание еды и команду /barcode.\n"
    "Стикеры, видео, аудио, документы и геолокацию пока не поддерживаю."
)

GENERIC_ERROR_TEXT = (
    "😔 Что-то пошло не так. Попробуйте ещё раз или отправьте команду /help."
)

SERVICE_ERROR_TEXT = (
    "😔 Сервис распознавания временно недоступен, попробуйте чуть позже."
)

INCOMPLETE_DRAFT_TEXT = (
    "Сначала завершите текущее блюдо: нажмите «✅ Сохранить» или «❌ Отмена» "
    "под карточкой блюда."
)

ONBOARDING_ACTIVE_TEXT = (
    "Сначала завершите заполнение анкеты. Если хотите начать заново, отправьте /start."
)


@router.message()
async def handle_unsupported(message: Message, state: FSMContext) -> None:
    current_state = await state.get_state()
    if current_state is not None and current_state.startswith(
        OnboardingStates.__name__
    ):
        await message.answer(ONBOARDING_ACTIVE_TEXT)
        return

    text = (message.text or "").strip()
    if text.startswith("/"):
        await message.answer(
            "🤔 Неизвестная команда. Отправьте /help, чтобы увидеть список возможностей."
        )
        return
    if message.text:
        await message.answer(INCOMPLETE_DRAFT_TEXT)
        return
    await message.answer(UNSUPPORTED_TEXT)


@router.callback_query()
async def handle_stale_callback(callback: CallbackQuery) -> None:
    await callback.answer(
        "Это действие больше неактуально. Отправьте блюдо заново.", show_alert=True
    )


async def error_handler(event: ErrorEvent) -> bool:
    logger.error(
        "Unhandled exception while processing update %s: %s",
        event.update.update_id,
        event.exception,
        exc_info=event.exception,
    )
    if isinstance(event.exception, ExternalAPIError):
        text = SERVICE_ERROR_TEXT
    else:
        text = GENERIC_ERROR_TEXT

    update = event.update
    try:
        if update.message is not None:
            await update.message.answer(text)
        elif update.callback_query is not None:
            await update.callback_query.answer(text, show_alert=True)
    except TelegramBadRequest:
        logger.warning("Failed to notify the user about an error")
    return True
