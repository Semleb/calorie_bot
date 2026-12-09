from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.keyboards import (
    ACTIVITY_LABELS,
    BTN_HELP,
    BTN_PROFILE,
    GENDER_LABELS,
    GOAL_LABELS,
    ActivityCallback,
    GenderCallback,
    GoalCallback,
    ProfileCallback,
    activity_keyboard,
    gender_keyboard,
    goal_keyboard,
    main_menu_keyboard,
    profile_keyboard,
)
from app.bot.states import OnboardingStates
from app.db.models import User
from app.db.repositories import UserRepository
from app.domain.nutrition import calculate_daily_norm

router = Router(name="start")

NEED_START_TEXT = (
    "Сначала пройдите регистрацию: отправьте команду /start и заполните анкету."
)

HELP_TEXT = (
    "ℹ️ <b>Как пользоваться ботом</b>\n\n"
    "📸 Отправьте <b>фото блюда</b> (можно с подписью, например «тарелка супа, 300 г») — "
    "я оценю калорийность и БЖУ.\n"
    "✍️ Или напишите <b>текстом</b>, что вы съели, например: «гречка 200 г и 2 вареных яйца».\n"
    "🏷 Отправьте <b>штрихкоды</b> командой "
    "<code>/barcode 4601234567890:150 4810557002015:50</code> — можно сразу "
    "несколько (от 1 до 10) через пробел, запятую или перенос строки. Вес "
    "необязателен: по умолчанию 100 г. Поиск идёт в открытой базе "
    "<b>Open Food Facts</b>, поэтому часть товаров может отсутствовать.\n\n"
    "📊 /today — сводка за сегодня\n"
    "📅 /week — сводка за последние 7 дней\n"
    "👤 /profile — ваш профиль и нормы\n\n"
    "После распознавания вы можете изменить вес, заменить неверно распознанный "
    "продукт, удалить лишнее или сохранить приём пищи в дневник."
)


def profile_text(user: User) -> str:
    activity = ACTIVITY_LABELS.get(user.activity_level, user.activity_level)
    goal = GOAL_LABELS.get(user.goal, user.goal)
    gender = GENDER_LABELS.get(user.gender, user.gender)
    return (
        "👤 <b>Ваш профиль</b>\n\n"
        f"Пол: {escape(gender)}\n"
        f"Возраст: {user.age} лет\n"
        f"Рост: {user.height_cm:g} см\n"
        f"Вес: {user.weight_kg:g} кг\n"
        f"Активность: {escape(activity)}\n"
        f"Цель: {escape(goal)}\n\n"
        f"🎯 Норма: <b>{user.daily_kcal_target} ккал</b>\n"
        f"Б: {user.daily_protein_target} г, "
        f"Ж: {user.daily_fat_target} г, "
        f"У: {user.daily_carbs_target} г"
    )


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    state: FSMContext,
    user: User | None,
) -> None:
    await state.clear()
    if user is not None:
        await message.answer(
            f"С возвращением, {escape(message.from_user.first_name if message.from_user else 'друг')}!\n\n"
            + profile_text(user),
            reply_markup=main_menu_keyboard(),
        )
        return
    await state.set_state(OnboardingStates.gender)
    await message.answer(
        "👋 Привет! Я CalorieBot — помогу считать калории и БЖУ.\n\n"
        "Давайте познакомимся. Укажите ваш пол:",
        reply_markup=gender_keyboard(),
    )


@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT, reply_markup=main_menu_keyboard())


@router.message(Command("profile"))
@router.message(F.text == BTN_PROFILE)
async def cmd_profile(message: Message, user: User | None) -> None:
    if user is None:
        await message.answer(NEED_START_TEXT)
        return
    await message.answer(profile_text(user), reply_markup=profile_keyboard())


@router.callback_query(ProfileCallback.filter(F.action == "restart"))
async def restart_onboarding(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    await state.set_state(OnboardingStates.gender)
    text = "🔁 Заполним анкету заново. Укажите ваш пол:"
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, reply_markup=gender_keyboard())
    elif callback.from_user is not None and callback.bot is not None:
        await callback.bot.send_message(
            callback.from_user.id, text, reply_markup=gender_keyboard()
        )


@router.callback_query(OnboardingStates.gender, GenderCallback.filter())
async def process_gender(
    callback: CallbackQuery,
    callback_data: GenderCallback,
    state: FSMContext,
) -> None:
    await callback.answer()
    await state.update_data(gender=callback_data.value)
    await state.set_state(OnboardingStates.age)
    text = "Отлично! Сколько вам полных лет? (10–100)"
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text)
    elif callback.from_user is not None and callback.bot is not None:
        await callback.bot.send_message(callback.from_user.id, text)


@router.message(OnboardingStates.age)
async def process_age(message: Message, state: FSMContext) -> None:
    age = _parse_int(message.text, minimum=10, maximum=100)
    if age is None:
        await message.answer("Пожалуйста, введите возраст целым числом от 10 до 100.")
        return
    await state.update_data(age=age)
    await state.set_state(OnboardingStates.height)
    await message.answer("Ваш рост в сантиметрах? (100–250)")


@router.message(OnboardingStates.height)
async def process_height(message: Message, state: FSMContext) -> None:
    height = _parse_float(message.text, minimum=100.0, maximum=250.0)
    if height is None:
        await message.answer("Пожалуйста, введите рост числом от 100 до 250 см.")
        return
    await state.update_data(height_cm=height)
    await state.set_state(OnboardingStates.weight)
    await message.answer("Ваш вес в килограммах? (30–300)")


@router.message(OnboardingStates.weight)
async def process_weight(message: Message, state: FSMContext) -> None:
    weight = _parse_float(message.text, minimum=30.0, maximum=300.0)
    if weight is None:
        await message.answer("Пожалуйста, введите вес числом от 30 до 300 кг.")
        return
    await state.update_data(weight_kg=weight)
    await state.set_state(OnboardingStates.activity)
    await message.answer(
        "Какой у вас уровень физической активности?",
        reply_markup=activity_keyboard(),
    )


@router.callback_query(OnboardingStates.activity, ActivityCallback.filter())
async def process_activity(
    callback: CallbackQuery,
    callback_data: ActivityCallback,
    state: FSMContext,
) -> None:
    if callback_data.value not in ACTIVITY_LABELS:
        await callback.answer("Неизвестный уровень активности", show_alert=True)
        return
    await callback.answer()
    await state.update_data(activity_level=callback_data.value)
    await state.set_state(OnboardingStates.goal)
    text = "Какая у вас цель?"
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, reply_markup=goal_keyboard())
    elif callback.from_user is not None and callback.bot is not None:
        await callback.bot.send_message(
            callback.from_user.id, text, reply_markup=goal_keyboard()
        )


@router.callback_query(OnboardingStates.goal, GoalCallback.filter())
async def process_goal(
    callback: CallbackQuery,
    callback_data: GoalCallback,
    state: FSMContext,
    user_repo: UserRepository,
) -> None:
    if callback_data.value not in GOAL_LABELS:
        await callback.answer("Неизвестная цель", show_alert=True)
        return
    await callback.answer()
    if callback.from_user is None:
        return
    data = await state.get_data()
    try:
        norm = calculate_daily_norm(
            gender=str(data["gender"]),
            age=int(data["age"]),
            height_cm=float(data["height_cm"]),
            weight_kg=float(data["weight_kg"]),
            activity_level=str(data["activity_level"]),
            goal=callback_data.value,
        )
    except (KeyError, TypeError, ValueError):
        await state.clear()
        text = "Что-то пошло не так. Пожалуйста, начните заново: /start"
        if isinstance(callback.message, Message):
            await callback.message.edit_text(text)
        return

    user = await user_repo.upsert_profile(
        telegram_id=callback.from_user.id,
        gender=str(data["gender"]),
        age=int(data["age"]),
        height_cm=float(data["height_cm"]),
        weight_kg=float(data["weight_kg"]),
        activity_level=str(data["activity_level"]),
        goal=callback_data.value,
        norm=norm,
    )
    await state.clear()

    text = (
        "✅ Анкета сохранена!\n\n"
        + profile_text(user)
        + "\n\n📸 Отправьте фото блюда, напишите, что вы съели, "
        "или используйте /barcode."
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text)
    if callback.bot is not None:
        await callback.bot.send_message(
            callback.from_user.id,
            "Главное меню открыто 👇",
            reply_markup=main_menu_keyboard(),
        )


def _parse_int(text: str | None, minimum: int, maximum: int) -> int | None:
    if text is None:
        return None
    stripped = text.strip()
    if not stripped.lstrip("+-").isdigit():
        return None
    value = int(stripped)
    if minimum <= value <= maximum:
        return value
    return None


def _parse_float(text: str | None, minimum: float, maximum: float) -> float | None:
    if text is None:
        return None
    try:
        value = float(text.strip().replace(",", "."))
    except ValueError:
        return None
    if minimum <= value <= maximum:
        return value
    return None
