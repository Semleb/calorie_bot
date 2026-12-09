from html import escape
from io import BytesIO
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.handlers.fallback import INCOMPLETE_DRAFT_TEXT
from app.bot.keyboards import (
    IngredientSelectCallback,
    MealActionCallback,
    cancel_keyboard,
    ingredient_select_keyboard,
    main_menu_keyboard,
    meal_card_keyboard,
)
from app.bot.states import MealEditStates
from app.clients.exceptions import ExternalAPIError, ProductNotFoundError
from app.db.models import User
from app.domain.models import DishAnalysis, Ingredient
from app.domain.nutrition import (
    calculate_dish_totals,
    calculate_ingredient_totals,
    recalculate_ingredient,
)
from app.services.analyzer import AnalyzerService, parse_barcode_input
from app.services.diary import DiaryService

router = Router(name="meal")

NEED_START_TEXT = (
    "Сначала пройдите регистрацию: отправьте команду /start и заполните анкету."
)
SERVICE_UNAVAILABLE_TEXT = (
    "😔 Сервис распознавания временно недоступен, попробуйте чуть позже."
)
NOT_FOOD_TEXT = (
    "🤔 Не удалось распознать еду на этом фото или в тексте.\n"
    "Попробуйте отправить более чёткое фото блюда или опишите приём пищи текстом."
)
CARD_PROMPT_TEXT = (
    "🍽 Проверьте распознанное блюдо.\n"
    "Можно изменить вес, заменить продукт, удалить лишнее или сохранить в дневник."
)

DRAFT_KEY = "draft"
SOURCE_KEY = "source_type"
EDIT_INDEX_KEY = "edit_index"
PROMPT_MESSAGE_KEY = "prompt_message_id"


def render_dish_card(analysis: DishAnalysis) -> str:
    lines: list[str] = [f"🍽 <b>{escape(analysis.dish_name or 'Блюдо')}</b>", ""]
    for ingredient in analysis.items:
        totals = calculate_ingredient_totals(ingredient)
        lines.append(
            f"• {escape(ingredient.name)} — {ingredient.weight_grams:g} г: "
            f"<b>{totals.kcal:.1f} ккал</b> "
            f"(Б {totals.protein:.1f}, Ж {totals.fat:.1f}, У {totals.carbs:.1f})"
        )

    totals = calculate_dish_totals(analysis.items)
    lines.extend(
        [
            "",
            "━━━━━━━━━━━━━━",
            f"🔥 <b>Итого: {totals.kcal:.1f} ккал</b>",
            f"Б: {totals.protein:.1f} г, Ж: {totals.fat:.1f} г, У: {totals.carbs:.1f} г",
            "",
            f"🎯 Уверенность: {round(analysis.confidence * 100)}%",
        ]
    )
    if analysis.notes:
        lines.append(f"💡 {escape(analysis.notes)}")
    return "\n".join(lines)


def _draft_from_data(data: dict[str, Any]) -> DishAnalysis | None:
    draft = data.get(DRAFT_KEY)
    if not isinstance(draft, dict):
        return None
    try:
        return DishAnalysis.model_validate(draft)
    except ValueError:
        return None


def _build_replacement_ingredient(
    replacement: DishAnalysis,
    weight_grams: float,
) -> Ingredient:
    total_weight = sum(item.weight_grams for item in replacement.items)
    if total_weight <= 0:
        raise ValueError("replacement analysis has no weight")

    name = (replacement.dish_name or replacement.items[0].name).strip()[:200]

    if len(replacement.items) == 1:
        source = replacement.items[0]
        return Ingredient(
            name=name or source.name,
            weight_grams=weight_grams,
            kcal_per_100g=source.kcal_per_100g,
            protein_per_100g=source.protein_per_100g,
            fat_per_100g=source.fat_per_100g,
            carbs_per_100g=source.carbs_per_100g,
        )

    def weighted(attribute: str) -> float:
        total = sum(
            getattr(item, attribute) * item.weight_grams
            for item in replacement.items
        )
        return round(total / total_weight, 1)

    return Ingredient(
        name=name or "Продукт",
        weight_grams=weight_grams,
        kcal_per_100g=weighted("kcal_per_100g"),
        protein_per_100g=weighted("protein_per_100g"),
        fat_per_100g=weighted("fat_per_100g"),
        carbs_per_100g=weighted("carbs_per_100g"),
    )


async def _send_processing(target: Message, text: str) -> Message | None:
    try:
        return await target.answer(text)
    except TelegramBadRequest:
        return None


async def _finish_processing(
    placeholder: Message | None,
    fallback: Message,
    text: str,
    reply_markup: Any = None,
) -> None:
    if placeholder is not None:
        try:
            await placeholder.edit_text(text, reply_markup=reply_markup)
            return
        except TelegramBadRequest:
            pass
    await fallback.answer(text, reply_markup=reply_markup)


async def _close_prompt(
    bot: Bot,
    chat_id: int,
    data: dict[str, Any],
    text: str,
) -> None:
    prompt_id = data.get(PROMPT_MESSAGE_KEY)
    if isinstance(prompt_id, int):
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=prompt_id,
                text=text,
                reply_markup=None,
            )
        except TelegramBadRequest:
            pass


async def _handle_analysis(
    message: Message,
    state: FSMContext,
    analysis: DishAnalysis,
    source_type: str,
    placeholder: Message | None = None,
) -> None:
    if not analysis.is_food or not analysis.items:
        notes = f"\n\n💡 {escape(analysis.notes)}" if analysis.notes else ""
        await _finish_processing(placeholder, message, NOT_FOOD_TEXT + notes)
        return
    await state.set_state(MealEditStates.card)
    await state.update_data(
        **{
            DRAFT_KEY: analysis.model_dump(),
            SOURCE_KEY: source_type,
        }
    )
    await _finish_processing(
        placeholder,
        message,
        CARD_PROMPT_TEXT + "\n\n" + render_dish_card(analysis),
        meal_card_keyboard(),
    )


@router.message(StateFilter(None), F.photo)
async def handle_photo(
    message: Message,
    state: FSMContext,
    bot: Bot,
    user: User | None,
    analyzer: AnalyzerService,
) -> None:
    if user is None:
        await message.answer(NEED_START_TEXT)
        return
    if not message.photo:
        await message.answer("Не удалось получить фото, попробуйте ещё раз.")
        return

    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    placeholder = await _send_processing(
        message, "⏳ Анализирую фото и считаю калории, подождите…"
    )
    buffer = BytesIO()
    try:
        await bot.download(message.photo[-1], destination=buffer)
    except (TelegramAPIError, OSError):
        await _finish_processing(
            placeholder, message, "Не удалось загрузить фото. Попробуйте ещё раз."
        )
        return

    try:
        analysis = await analyzer.analyze_photo(buffer.getvalue(), hint=message.caption)
    except ExternalAPIError:
        await _finish_processing(placeholder, message, SERVICE_UNAVAILABLE_TEXT)
        return
    except ValueError:
        await _finish_processing(
            placeholder,
            message,
            "Не удалось обработать изображение. Попробуйте отправить другое фото.",
        )
        return

    await _handle_analysis(message, state, analysis, "photo", placeholder)


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def handle_text(
    message: Message,
    state: FSMContext,
    bot: Bot,
    user: User | None,
    analyzer: AnalyzerService,
) -> None:
    if user is None:
        await message.answer(NEED_START_TEXT)
        return
    text = (message.text or "").strip()
    if not text:
        return
    if len(text) > 2000:
        await message.answer(
            "Описание слишком длинное. Пожалуйста, сократите его до 2000 символов."
        )
        return

    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    placeholder = await _send_processing(
        message, "⏳ Считаю калории по описанию, подождите…"
    )
    try:
        analysis = await analyzer.analyze_text(text)
    except ExternalAPIError:
        await _finish_processing(placeholder, message, SERVICE_UNAVAILABLE_TEXT)
        return
    except ValueError:
        await _finish_processing(
            placeholder,
            message,
            "Не удалось разобрать описание. Попробуйте переформулировать.",
        )
        return

    await _handle_analysis(message, state, analysis, "text", placeholder)


@router.message(StateFilter(None), Command("barcode"))
async def handle_barcode(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    bot: Bot,
    user: User | None,
    analyzer: AnalyzerService,
) -> None:
    if user is None:
        await message.answer(NEED_START_TEXT)
        return
    raw = (command.args or "").strip()
    if not raw:
        await message.answer(
            "🏷 Укажите штрихкод(ы) после команды, например:\n"
            "<code>/barcode 4601234567890:150 4810557002015:50</code>\n\n"
            "Можно указать от 1 до 10 кодов через пробел, запятую или перенос "
            "строки. Вес необязателен: по умолчанию 100 г.\n"
            "Поиск выполняется в открытой базе <b>Open Food Facts</b>, "
            "поэтому часть товаров может отсутствовать."
        )
        return

    try:
        barcode_items = parse_barcode_input(raw)
    except ValueError as exc:
        await message.answer(f"⚠️ {exc}")
        return

    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    placeholder = await _send_processing(
        message,
        f"⏳ Ищу продукты в базе Open Food Facts "
        f"({len(barcode_items)} шт.), подождите…",
    )
    try:
        analysis = await analyzer.analyze_barcodes(barcode_items)
    except ProductNotFoundError:
        await _finish_processing(
            placeholder,
            message,
            "😔 Ни один продукт не найден в базе <b>Open Food Facts</b>.\n"
            "Проверьте штрихкоды или опишите продукты текстом.",
        )
        return
    except ValueError as exc:
        await _finish_processing(placeholder, message, f"⚠️ {exc}")
        return
    except ExternalAPIError:
        await _finish_processing(placeholder, message, SERVICE_UNAVAILABLE_TEXT)
        return

    await _handle_analysis(message, state, analysis, "barcode", placeholder)


@router.callback_query(
    StateFilter(MealEditStates.card), MealActionCallback.filter(F.action == "save")
)
async def save_draft(
    callback: CallbackQuery,
    state: FSMContext,
    user: User | None,
    diary: DiaryService,
) -> None:
    await callback.answer()
    if user is None:
        await _edit_message(callback, NEED_START_TEXT)
        await state.clear()
        return

    data = await state.get_data()
    analysis = _draft_from_data(data)
    if analysis is None:
        await _edit_message(callback, "Черновик не найден. Отправьте блюдо заново.")
        await state.clear()
        return

    source_type = str(data.get(SOURCE_KEY, "text"))
    try:
        await diary.save_meal(user, analysis, source_type)
    except ValueError:
        await _edit_message(
            callback, "Не удалось сохранить приём пищи. Попробуйте отправить блюдо заново."
        )
        await state.clear()
        return

    await state.clear()
    summary = await diary.get_daily_summary(user)
    percent = (
        round(summary.consumed_kcal / summary.target_kcal * 100)
        if summary.target_kcal > 0
        else 0
    )
    remaining = max(summary.remaining_kcal, 0.0)
    text = (
        f"✅ «{escape(analysis.dish_name or 'Блюдо')}» сохранено в дневник.\n\n"
        f"🔥 Съедено сегодня: {summary.consumed_kcal:.0f} / "
        f"{summary.target_kcal:.0f} ккал ({percent}%).\n"
        f"Осталось: {remaining:.0f} ккал.\n\n"
        "📊 Посмотреть день целиком: /today"
    )
    await _edit_message(callback, text)
    if callback.from_user is not None and callback.bot is not None:
        await callback.bot.send_message(
            callback.from_user.id,
            "Что дальше?",
            reply_markup=main_menu_keyboard(),
        )


@router.callback_query(
    StateFilter(MealEditStates.card), MealActionCallback.filter(F.action == "edit")
)
async def choose_item_to_edit(
    callback: CallbackQuery, state: FSMContext
) -> None:
    await callback.answer()
    data = await state.get_data()
    analysis = _draft_from_data(data)
    if analysis is None:
        await _edit_message(callback, "Черновик не найден. Отправьте блюдо заново.")
        await state.clear()
        return
    await _edit_message(
        callback,
        "✏️ Выберите ингредиент, у которого хотите изменить вес:",
        ingredient_select_keyboard([item.name for item in analysis.items], "edit"),
    )


@router.callback_query(
    StateFilter(MealEditStates.card), MealActionCallback.filter(F.action == "replace")
)
async def choose_item_to_replace(
    callback: CallbackQuery, state: FSMContext
) -> None:
    await callback.answer()
    data = await state.get_data()
    analysis = _draft_from_data(data)
    if analysis is None:
        await _edit_message(callback, "Черновик не найден. Отправьте блюдо заново.")
        await state.clear()
        return
    await _edit_message(
        callback,
        "🔄 Выберите продукт, который распознан неверно:",
        ingredient_select_keyboard([item.name for item in analysis.items], "replace"),
    )


@router.callback_query(
    StateFilter(MealEditStates.card),
    MealActionCallback.filter(F.action == "delete_item"),
)
async def choose_item_to_delete(
    callback: CallbackQuery, state: FSMContext
) -> None:
    await callback.answer()
    data = await state.get_data()
    analysis = _draft_from_data(data)
    if analysis is None:
        await _edit_message(callback, "Черновик не найден. Отправьте блюдо заново.")
        await state.clear()
        return
    await _edit_message(
        callback,
        "🗑 Выберите ингредиент, который хотите удалить:",
        ingredient_select_keyboard([item.name for item in analysis.items], "delete"),
    )


@router.callback_query(
    StateFilter(MealEditStates.card), MealActionCallback.filter(F.action == "back")
)
async def back_to_card(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    analysis = _draft_from_data(data)
    if analysis is None:
        await _edit_message(callback, "Черновик не найден. Отправьте блюдо заново.")
        await state.clear()
        return
    await _edit_message(
        callback, render_dish_card(analysis), meal_card_keyboard()
    )


@router.callback_query(
    StateFilter(MealEditStates.card),
    IngredientSelectCallback.filter(F.action == "edit"),
)
async def start_weight_edit(
    callback: CallbackQuery,
    callback_data: IngredientSelectCallback,
    state: FSMContext,
) -> None:
    await callback.answer()
    data = await state.get_data()
    analysis = _draft_from_data(data)
    if analysis is None or not (0 <= callback_data.index < len(analysis.items)):
        await _edit_message(callback, "Черновик не найден. Отправьте блюдо заново.")
        await state.clear()
        return
    ingredient = analysis.items[callback_data.index]
    await state.update_data(
        {
            EDIT_INDEX_KEY: callback_data.index,
            PROMPT_MESSAGE_KEY: (
                callback.message.message_id
                if isinstance(callback.message, Message)
                else None
            ),
        }
    )
    await state.set_state(MealEditStates.waiting_weight)
    await _edit_message(
        callback,
        f"✏️ Введите новый вес для «{escape(ingredient.name)}» в граммах (1–5000):",
        cancel_keyboard(),
    )


@router.callback_query(
    StateFilter(MealEditStates.card),
    IngredientSelectCallback.filter(F.action == "replace"),
)
async def start_product_replacement(
    callback: CallbackQuery,
    callback_data: IngredientSelectCallback,
    state: FSMContext,
) -> None:
    await callback.answer()
    data = await state.get_data()
    analysis = _draft_from_data(data)
    if analysis is None or not (0 <= callback_data.index < len(analysis.items)):
        await _edit_message(callback, "Черновик не найден. Отправьте блюдо заново.")
        await state.clear()
        return
    ingredient = analysis.items[callback_data.index]
    await state.update_data(
        {
            EDIT_INDEX_KEY: callback_data.index,
            PROMPT_MESSAGE_KEY: (
                callback.message.message_id
                if isinstance(callback.message, Message)
                else None
            ),
        }
    )
    await state.set_state(MealEditStates.waiting_replacement)
    await _edit_message(
        callback,
        f"🔄 Что на самом деле вместо «{escape(ingredient.name)}»?\n\n"
        "Отправьте название или описание продукта текстом, "
        "например: «мёд» или «яблочное повидло».\n"
        f"Вес останется прежним: {ingredient.weight_grams:g} г.",
        cancel_keyboard(),
    )


@router.callback_query(
    StateFilter(MealEditStates.card),
    IngredientSelectCallback.filter(F.action == "delete"),
)
async def delete_ingredient(
    callback: CallbackQuery,
    callback_data: IngredientSelectCallback,
    state: FSMContext,
) -> None:
    await callback.answer()
    data = await state.get_data()
    analysis = _draft_from_data(data)
    if analysis is None:
        await _edit_message(callback, "Черновик не найден. Отправьте блюдо заново.")
        await state.clear()
        return
    if not (0 <= callback_data.index < len(analysis.items)):
        await _edit_message(callback, "Ингредиент не найден.")
        return

    remaining_items = [
        item for index, item in enumerate(analysis.items) if index != callback_data.index
    ]
    if not remaining_items:
        await state.clear()
        await _edit_message(
            callback,
            "🗑 Вы удалили последний ингредиент — черновик автоматически отменён.",
        )
        return

    updated = analysis.model_copy(update={"items": remaining_items})
    await state.update_data({DRAFT_KEY: updated.model_dump()})
    await _edit_message(
        callback, render_dish_card(updated), meal_card_keyboard()
    )


@router.message(MealEditStates.waiting_weight)
async def process_new_weight(
    message: Message,
    state: FSMContext,
    bot: Bot,
) -> None:
    data = await state.get_data()
    analysis = _draft_from_data(data)
    index = data.get(EDIT_INDEX_KEY)
    if analysis is None or not isinstance(index, int) or not (
        0 <= index < len(analysis.items)
    ):
        await state.clear()
        await message.answer("Черновик не найден. Отправьте блюдо заново.")
        return

    raw = (message.text or "").strip().replace(",", ".")
    try:
        weight = float(raw)
    except ValueError:
        await message.answer("Пожалуйста, введите вес числом в граммах, например 150.")
        return
    if not 1.0 <= weight <= 5000.0:
        await message.answer("Вес должен быть от 1 до 5000 граммов. Попробуйте ещё раз.")
        return

    updated_items = list(analysis.items)
    updated_items[index] = recalculate_ingredient(analysis.items[index], weight)
    updated = analysis.model_copy(update={"items": updated_items})
    await _close_prompt(bot, message.chat.id, data, "✅ Вес обновлён.")
    await state.update_data(
        {
            DRAFT_KEY: updated.model_dump(),
            EDIT_INDEX_KEY: None,
            PROMPT_MESSAGE_KEY: None,
        }
    )
    await state.set_state(MealEditStates.card)
    await message.answer(
        "✅ Вес обновлён.\n\n" + render_dish_card(updated),
        reply_markup=meal_card_keyboard(),
    )


@router.message(MealEditStates.waiting_replacement)
async def process_product_replacement(
    message: Message,
    state: FSMContext,
    bot: Bot,
    analyzer: AnalyzerService,
) -> None:
    data = await state.get_data()
    analysis = _draft_from_data(data)
    index = data.get(EDIT_INDEX_KEY)
    if analysis is None or not isinstance(index, int) or not (
        0 <= index < len(analysis.items)
    ):
        await state.clear()
        await message.answer("Черновик не найден. Отправьте блюдо заново.")
        return

    text = (message.text or "").strip()
    if not text:
        await message.answer(
            "Пожалуйста, отправьте название или описание продукта текстом."
        )
        return
    if len(text) > 500:
        await message.answer(
            "Описание слишком длинное. Сократите его до 500 символов."
        )
        return

    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    try:
        replacement = await analyzer.analyze_text(text)
    except ExternalAPIError:
        await message.answer(SERVICE_UNAVAILABLE_TEXT)
        return
    except ValueError:
        await message.answer(
            "Не удалось распознать продукт. Опишите его иначе."
        )
        return

    if not replacement.is_food or not replacement.items:
        await message.answer(
            "🤔 Не удалось распознать продукт. Попробуйте описать его иначе, "
            "например «мёд» или «яблочное повидло»."
        )
        return

    original = analysis.items[index]
    try:
        new_ingredient = _build_replacement_ingredient(
            replacement, original.weight_grams
        )
    except ValueError:
        await message.answer("Не удалось пересчитать продукт. Попробуйте ещё раз.")
        return

    updated_items = list(analysis.items)
    updated_items[index] = new_ingredient
    dish_name = (
        new_ingredient.name if len(updated_items) == 1 else analysis.dish_name
    )
    updated = analysis.model_copy(
        update={
            "items": updated_items,
            "dish_name": dish_name,
            "confidence": replacement.confidence,
            "notes": None,
        }
    )
    await _close_prompt(bot, message.chat.id, data, "🔄 Продукт заменён.")
    await state.update_data(
        {
            DRAFT_KEY: updated.model_dump(),
            EDIT_INDEX_KEY: None,
            PROMPT_MESSAGE_KEY: None,
        }
    )
    await state.set_state(MealEditStates.card)
    await message.answer(
        f"🔄 «{escape(original.name)}» заменён на "
        f"«{escape(new_ingredient.name)}».\n\n" + render_dish_card(updated),
        reply_markup=meal_card_keyboard(),
    )


@router.message(StateFilter(MealEditStates.card))
async def remind_to_finish_draft(message: Message) -> None:
    await message.answer(INCOMPLETE_DRAFT_TEXT)


@router.callback_query(
    StateFilter(MealEditStates), MealActionCallback.filter(F.action == "cancel")
)
async def cancel_draft(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    await _edit_message(callback, "❌ Черновик отменён. Отправьте новое блюдо.")


async def _edit_message(
    callback: CallbackQuery,
    text: str,
    reply_markup: Any = None,
) -> None:
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text, reply_markup=reply_markup)
            return
        except TelegramBadRequest:
            pass
    if callback.from_user is not None and callback.bot is not None:
        await callback.bot.send_message(
            callback.from_user.id, text, reply_markup=reply_markup
        )
