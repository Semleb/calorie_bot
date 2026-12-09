from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

BTN_TODAY = "📊 Сегодня"
BTN_WEEK = "📅 Неделя"
BTN_PROFILE = "👤 Профиль"
BTN_HELP = "ℹ️ Помощь"

MAIN_MENU_BUTTONS: tuple[str, ...] = (BTN_TODAY, BTN_WEEK, BTN_PROFILE, BTN_HELP)

ACTIVITY_LABELS: dict[str, str] = {
    "sedentary": "🪑 Сидячий образ жизни",
    "light": "🚶 Небольшая активность (1-2 тренировки)",
    "moderate": "🏃 Средняя активность (3-5 тренировок)",
    "active": "🚴 Высокая активность (6-7 тренировок)",
    "very_active": "🏋️ Очень высокая (физическая работа + спорт)",
}

GOAL_LABELS: dict[str, str] = {
    "lose": "📉 Похудение (-15%)",
    "maintain": "⚖️ Поддержание веса",
    "gain": "📈 Набор массы (+15%)",
}

GENDER_LABELS: dict[str, str] = {
    "male": "Мужской",
    "female": "Женский",
}


class GenderCallback(CallbackData, prefix="gender"):
    value: str


class ActivityCallback(CallbackData, prefix="activity"):
    value: str


class GoalCallback(CallbackData, prefix="goal"):
    value: str


class MealActionCallback(CallbackData, prefix="meal"):
    action: str


class IngredientSelectCallback(CallbackData, prefix="ingredient"):
    action: str
    index: int


class DiaryDeleteCallback(CallbackData, prefix="diary_del"):
    meal_id: int


class ProfileCallback(CallbackData, prefix="profile"):
    action: str


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()
    for label in MAIN_MENU_BUTTONS:
        builder.add(KeyboardButton(text=label))
    builder.adjust(2, 2)
    return builder.as_markup(resize_keyboard=True)


def gender_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👨 Мужской", callback_data=GenderCallback(value="male"))
    builder.button(text="👩 Женский", callback_data=GenderCallback(value="female"))
    builder.adjust(2)
    return builder.as_markup()


def activity_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for value, label in ACTIVITY_LABELS.items():
        builder.button(text=label, callback_data=ActivityCallback(value=value))
    builder.adjust(1)
    return builder.as_markup()


def goal_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for value, label in GOAL_LABELS.items():
        builder.button(text=label, callback_data=GoalCallback(value=value))
    builder.adjust(1)
    return builder.as_markup()


def meal_card_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Сохранить", callback_data=MealActionCallback(action="save"))
    builder.button(
        text="✏️ Изменить вес", callback_data=MealActionCallback(action="edit")
    )
    builder.button(
        text="🔄 Заменить продукт",
        callback_data=MealActionCallback(action="replace"),
    )
    builder.button(
        text="🗑 Удалить ингредиент",
        callback_data=MealActionCallback(action="delete_item"),
    )
    builder.button(text="❌ Отмена", callback_data=MealActionCallback(action="cancel"))
    builder.adjust(1, 2, 1, 1)
    return builder.as_markup()


def ingredient_select_keyboard(
    item_names: list[str], action: str
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for index, name in enumerate(item_names):
        label = name if len(name) <= 40 else name[:37] + "..."
        builder.button(
            text=label,
            callback_data=IngredientSelectCallback(action=action, index=index),
        )
    builder.button(text="↩️ Назад", callback_data=MealActionCallback(action="back"))
    builder.adjust(1)
    return builder.as_markup()


def diary_delete_keyboard(meals: list[tuple[int, str, str]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for meal_id, time_label, dish_name in meals:
        label = f"🗑 {time_label} {dish_name}"
        if len(label) > 60:
            label = label[:57] + "..."
        builder.button(text=label, callback_data=DiaryDeleteCallback(meal_id=meal_id))
    builder.adjust(1)
    return builder.as_markup()


def cancel_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data=MealActionCallback(action="cancel"))
    return builder.as_markup()


def profile_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🔄 Пройти анкету заново",
        callback_data=ProfileCallback(action="restart"),
    )
    return builder.as_markup()
