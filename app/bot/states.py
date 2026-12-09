from aiogram.fsm.state import State, StatesGroup


class OnboardingStates(StatesGroup):
    gender = State()
    age = State()
    height = State()
    weight = State()
    activity = State()
    goal = State()


class MealEditStates(StatesGroup):
    card = State()
    waiting_weight = State()
    waiting_replacement = State()
