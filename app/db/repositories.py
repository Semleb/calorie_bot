from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import FoodCache, Meal, MealItem, User
from app.domain.models import DailyNorm, DishAnalysis


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_telegram_id(self, telegram_id: int) -> User | None:
        result = await self._session.execute(
            select(User).where(User.telegram_id == telegram_id)
        )
        return result.scalar_one_or_none()

    async def get_by_id(self, user_id: int) -> User | None:
        return await self._session.get(User, user_id)

    async def upsert_profile(
        self,
        telegram_id: int,
        gender: str,
        age: int,
        height_cm: float,
        weight_kg: float,
        activity_level: str,
        goal: str,
        norm: DailyNorm,
    ) -> User:
        user = await self.get_by_telegram_id(telegram_id)
        if user is None:
            user = User(telegram_id=telegram_id)
            self._session.add(user)
        user.gender = gender
        user.age = age
        user.height_cm = height_cm
        user.weight_kg = weight_kg
        user.activity_level = activity_level
        user.goal = goal
        user.daily_kcal_target = norm.kcal
        user.daily_protein_target = norm.protein
        user.daily_fat_target = norm.fat
        user.daily_carbs_target = norm.carbs
        await self._session.flush()
        return user


class MealRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_meal(
        self,
        user_id: int,
        dish_name: str,
        source_type: str,
        analysis: DishAnalysis,
        totals_kcal: float,
        totals_protein: float,
        totals_fat: float,
        totals_carbs: float,
    ) -> Meal:
        meal = Meal(
            user_id=user_id,
            dish_name=dish_name,
            source_type=source_type,
            total_kcal=totals_kcal,
            total_protein=totals_protein,
            total_fat=totals_fat,
            total_carbs=totals_carbs,
        )
        for ingredient in analysis.items:
            meal.items.append(
                MealItem(
                    name=ingredient.name,
                    weight_grams=ingredient.weight_grams,
                    kcal_per_100g=ingredient.kcal_per_100g,
                    protein_per_100g=ingredient.protein_per_100g,
                    fat_per_100g=ingredient.fat_per_100g,
                    carbs_per_100g=ingredient.carbs_per_100g,
                )
            )
        self._session.add(meal)
        await self._session.flush()
        return meal

    async def get_meal(self, meal_id: int, user_id: int | None = None) -> Meal | None:
        query = select(Meal).where(Meal.id == meal_id).options(selectinload(Meal.items))
        if user_id is not None:
            query = query.where(Meal.user_id == user_id)
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def get_meals_for_day(self, user_id: int, day: date) -> list[Meal]:
        day_start = datetime.combine(day, datetime.min.time())
        day_end = day_start + timedelta(days=1)
        result = await self._session.execute(
            select(Meal)
            .where(
                Meal.user_id == user_id,
                Meal.created_at >= day_start,
                Meal.created_at < day_end,
            )
            .options(selectinload(Meal.items))
            .order_by(Meal.created_at.asc())
        )
        return list(result.scalars().all())

    async def get_meals_for_range(
        self, user_id: int, start_day: date, end_day: date
    ) -> list[Meal]:
        range_start = datetime.combine(start_day, datetime.min.time())
        range_end = datetime.combine(end_day, datetime.min.time()) + timedelta(days=1)
        result = await self._session.execute(
            select(Meal)
            .where(
                Meal.user_id == user_id,
                Meal.created_at >= range_start,
                Meal.created_at < range_end,
            )
            .options(selectinload(Meal.items))
            .order_by(Meal.created_at.asc())
        )
        return list(result.scalars().all())

    async def delete_meal(self, meal_id: int, user_id: int) -> bool:
        meal = await self.get_meal(meal_id, user_id)
        if meal is None:
            return False
        await self._session.delete(meal)
        await self._session.flush()
        return True

    async def daily_totals(self, user_id: int, day: date) -> tuple[float, float, float, float]:
        day_start = datetime.combine(day, datetime.min.time())
        day_end = day_start + timedelta(days=1)
        result = await self._session.execute(
            select(
                func.coalesce(func.sum(Meal.total_kcal), 0.0),
                func.coalesce(func.sum(Meal.total_protein), 0.0),
                func.coalesce(func.sum(Meal.total_fat), 0.0),
                func.coalesce(func.sum(Meal.total_carbs), 0.0),
            ).where(
                Meal.user_id == user_id,
                Meal.created_at >= day_start,
                Meal.created_at < day_end,
            )
        )
        row = result.one()
        return (
            float(row[0] or 0.0),
            float(row[1] or 0.0),
            float(row[2] or 0.0),
            float(row[3] or 0.0),
        )


class CacheRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, cache_key: str, ttl_days: int = 7) -> str | None:
        entry = await self._session.get(FoodCache, cache_key)
        if entry is None:
            return None
        if entry.created_at < datetime.now() - timedelta(days=ttl_days):
            await self._session.delete(entry)
            await self._session.flush()
            return None
        return entry.payload_json

    async def set(self, cache_key: str, payload_json: str) -> None:
        entry = await self._session.get(FoodCache, cache_key)
        if entry is None:
            entry = FoodCache(cache_key=cache_key, payload_json=payload_json)
            self._session.add(entry)
        else:
            entry.payload_json = payload_json
            entry.created_at = datetime.now()
        await self._session.flush()

    async def clear(self) -> None:
        await self._session.execute(delete(FoodCache))
        await self._session.flush()
