from datetime import date, datetime, timedelta

from app.db.models import Meal, User
from app.db.repositories import MealRepository
from app.domain.models import DailySummary, DishAnalysis
from app.domain.nutrition import calculate_dish_totals

VALID_SOURCE_TYPES = frozenset({"photo", "text", "barcode"})
WEEK_DAYS = 7


class DiaryService:
    def __init__(self, meal_repository: MealRepository) -> None:
        self._meals = meal_repository

    async def save_meal(
        self,
        user: User,
        analysis: DishAnalysis,
        source_type: str,
    ) -> Meal:
        if source_type not in VALID_SOURCE_TYPES:
            raise ValueError(f"unsupported source type: {source_type!r}")
        if not analysis.is_food or not analysis.items:
            raise ValueError("cannot save an analysis without food items")

        totals = calculate_dish_totals(analysis.items)
        return await self._meals.create_meal(
            user_id=user.id,
            dish_name=analysis.dish_name or "Блюдо",
            source_type=source_type,
            analysis=analysis,
            totals_kcal=totals.kcal,
            totals_protein=totals.protein,
            totals_fat=totals.fat,
            totals_carbs=totals.carbs,
        )

    async def delete_meal(self, user_id: int, meal_id: int) -> bool:
        return await self._meals.delete_meal(meal_id, user_id)

    async def get_day_meals(self, user_id: int, day: date | None = None) -> list[Meal]:
        target_day = day or date.today()
        return await self._meals.get_meals_for_day(user_id, target_day)

    async def get_daily_summary(
        self, user: User, day: date | None = None
    ) -> DailySummary:
        target_day = day or date.today()
        kcal, protein, fat, carbs = await self._meals.daily_totals(user.id, target_day)
        meals = await self._meals.get_meals_for_day(user.id, target_day)
        return DailySummary(
            date=target_day,
            consumed_kcal=round(kcal, 1),
            consumed_protein=round(protein, 1),
            consumed_fat=round(fat, 1),
            consumed_carbs=round(carbs, 1),
            target_kcal=float(user.daily_kcal_target),
            target_protein=float(user.daily_protein_target),
            target_fat=float(user.daily_fat_target),
            target_carbs=float(user.daily_carbs_target),
            meals_count=len(meals),
        )

    async def get_week_summaries(
        self, user: User, end_day: date | None = None
    ) -> list[DailySummary]:
        end = end_day or date.today()
        start = end - timedelta(days=WEEK_DAYS - 1)
        meals = await self._meals.get_meals_for_range(user.id, start, end)

        per_day: dict[date, tuple[float, float, float, float, int]] = {}
        for offset in range(WEEK_DAYS):
            per_day[start + timedelta(days=offset)] = (0.0, 0.0, 0.0, 0.0, 0)

        for meal in meals:
            meal_day = meal.created_at.date()
            if meal_day not in per_day:
                continue
            kcal, protein, fat, carbs, count = per_day[meal_day]
            per_day[meal_day] = (
                kcal + meal.total_kcal,
                protein + meal.total_protein,
                fat + meal.total_fat,
                carbs + meal.total_carbs,
                count + 1,
            )

        summaries: list[DailySummary] = []
        for day in sorted(per_day):
            kcal, protein, fat, carbs, count = per_day[day]
            summaries.append(
                DailySummary(
                    date=day,
                    consumed_kcal=round(kcal, 1),
                    consumed_protein=round(protein, 1),
                    consumed_fat=round(fat, 1),
                    consumed_carbs=round(carbs, 1),
                    target_kcal=float(user.daily_kcal_target),
                    target_protein=float(user.daily_protein_target),
                    target_fat=float(user.daily_fat_target),
                    target_carbs=float(user.daily_carbs_target),
                    meals_count=count,
                )
            )
        return summaries

    @staticmethod
    def today() -> date:
        return date.today()

    @staticmethod
    def now() -> datetime:
        return datetime.now()
