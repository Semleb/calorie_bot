from datetime import date
from html import escape
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.bot.keyboards import (
    BTN_TODAY,
    BTN_WEEK,
    DiaryDeleteCallback,
    diary_delete_keyboard,
)
from app.db.models import Meal, User
from app.domain.models import DailySummary
from app.services.diary import DiaryService

router = Router(name="stats")

NEED_START_TEXT = (
    "Сначала пройдите регистрацию: отправьте команду /start и заполните анкету."
)

WEEKDAY_NAMES: tuple[str, ...] = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
PROGRESS_BAR_WIDTH = 10


def progress_bar(consumed: float, target: float, width: int = PROGRESS_BAR_WIDTH) -> str:
    if target <= 0:
        return f"[{'░' * width}] 0%"
    ratio = consumed / target
    filled = min(max(int(round(ratio * width)), 0), width)
    percent = max(round(ratio * 100), 0)
    return f"[{'█' * filled}{'░' * (width - filled)}] {percent}%"


def _build_today_view(
    meals: list[Meal], summary: DailySummary
) -> tuple[str, InlineKeyboardMarkup | None]:
    bar = progress_bar(summary.consumed_kcal, summary.target_kcal)
    lines = [
        f"📊 <b>Сводка за сегодня ({summary.date.strftime('%d.%m.%Y')})</b>",
        "",
        f"🔥 Калории: <b>{summary.consumed_kcal:.0f} / {summary.target_kcal:.0f} ккал</b>",
        bar,
        f"Б: {summary.consumed_protein:.1f} / {summary.target_protein:.0f} г, "
        f"Ж: {summary.consumed_fat:.1f} / {summary.target_fat:.0f} г, "
        f"У: {summary.consumed_carbs:.1f} / {summary.target_carbs:.0f} г",
    ]
    remaining = summary.remaining_kcal
    if remaining >= 0:
        lines.append(f"✅ Осталось: {remaining:.0f} ккал")
    else:
        lines.append(f"⚠️ Перебор: {abs(remaining):.0f} ккал")

    lines.extend(["", f"🍽 Приёмы пищи: {len(meals)}"])
    if not meals:
        lines.append("Пока пусто. Отправьте фото блюда или опишите, что вы съели.")
        return "\n".join(lines), None

    buttons: list[tuple[int, str, str]] = []
    for meal in meals:
        time_label = meal.created_at.strftime("%H:%M")
        lines.append(
            f"• {time_label} — {escape(meal.dish_name)} — "
            f"<b>{meal.total_kcal:.0f} ккал</b>"
        )
        buttons.append((meal.id, time_label, meal.dish_name))

    return "\n".join(lines), diary_delete_keyboard(buttons)


@router.message(Command("today"))
@router.message(F.text == BTN_TODAY)
async def cmd_today(message: Message, user: User | None, diary: DiaryService) -> None:
    if user is None:
        await message.answer(NEED_START_TEXT)
        return
    meals = await diary.get_day_meals(user.id)
    summary = await diary.get_daily_summary(user)
    text, keyboard = _build_today_view(meals, summary)
    await message.answer(text, reply_markup=keyboard)


@router.message(Command("week"))
@router.message(F.text == BTN_WEEK)
async def cmd_week(message: Message, user: User | None, diary: DiaryService) -> None:
    if user is None:
        await message.answer(NEED_START_TEXT)
        return
    summaries = await diary.get_week_summaries(user)
    if not summaries:
        await message.answer("Пока нет данных для статистики.")
        return

    lines = ["📅 <b>Сводка за последние 7 дней</b>", ""]
    for summary in summaries:
        weekday = WEEKDAY_NAMES[summary.date.weekday()]
        mark = "✅" if summary.meals_count > 0 and summary.is_within_norm else "⚠️"
        if summary.meals_count == 0:
            mark = "⚪"
        lines.append(
            f"{weekday} {summary.date.strftime('%d.%m')} — "
            f"{summary.consumed_kcal:.0f} / {summary.target_kcal:.0f} ккал {mark}"
        )

    days_with_meals = [s for s in summaries if s.meals_count > 0]
    average = (
        sum(s.consumed_kcal for s in summaries) / len(summaries) if summaries else 0.0
    )
    within_norm = sum(
        1 for s in days_with_meals if s.is_within_norm
    )
    lines.extend(
        [
            "",
            f"📈 Среднее за 7 дней: <b>{average:.0f} ккал/день</b>",
            f"🎯 Дней в рамках нормы: <b>{within_norm}</b> из {len(days_with_meals)}",
        ]
    )
    await message.answer("\n".join(lines))


@router.callback_query(DiaryDeleteCallback.filter())
async def delete_diary_entry(
    callback: CallbackQuery,
    callback_data: DiaryDeleteCallback,
    user: User | None,
    diary: DiaryService,
) -> None:
    if user is None:
        await callback.answer("Сначала пройдите /start", show_alert=True)
        return
    deleted = await diary.delete_meal(user.id, callback_data.meal_id)
    if not deleted:
        await callback.answer("Запись уже удалена", show_alert=True)
        return
    await callback.answer("Запись удалена")

    meals = await diary.get_day_meals(user.id, date.today())
    summary = await diary.get_daily_summary(user, date.today())
    text, keyboard = _build_today_view(meals, summary)
    await _safe_edit(callback, text, keyboard)


async def _safe_edit(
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
