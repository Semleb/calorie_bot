from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Ingredient(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    weight_grams: float = Field(gt=0, le=5000)
    kcal_per_100g: float = Field(ge=0, le=950)
    protein_per_100g: float = Field(ge=0, le=100)
    fat_per_100g: float = Field(ge=0, le=100)
    carbs_per_100g: float = Field(ge=0, le=100)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("ingredient name must not be blank")
        return value.strip()


class NutritionTotals(BaseModel):
    kcal: float = Field(ge=0)
    protein: float = Field(ge=0)
    fat: float = Field(ge=0)
    carbs: float = Field(ge=0)


class DishAnalysis(BaseModel):
    is_food: bool
    dish_name: str = Field(default="", max_length=200)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    notes: str | None = Field(default=None, max_length=1000)
    items: list[Ingredient] = Field(default_factory=list)

    @field_validator("dish_name")
    @classmethod
    def _dish_name_strip(cls, value: str) -> str:
        return value.strip()


class DailyNorm(BaseModel):
    kcal: int = Field(ge=0)
    protein: int = Field(ge=0)
    fat: int = Field(ge=0)
    carbs: int = Field(ge=0)


class DailySummary(BaseModel):
    date: date
    consumed_kcal: float = Field(default=0.0, ge=0)
    consumed_protein: float = Field(default=0.0, ge=0)
    consumed_fat: float = Field(default=0.0, ge=0)
    consumed_carbs: float = Field(default=0.0, ge=0)
    target_kcal: float = Field(default=0.0, ge=0)
    target_protein: float = Field(default=0.0, ge=0)
    target_fat: float = Field(default=0.0, ge=0)
    target_carbs: float = Field(default=0.0, ge=0)
    meals_count: int = Field(default=0, ge=0)

    @property
    def remaining_kcal(self) -> float:
        return round(self.target_kcal - self.consumed_kcal, 1)

    @property
    def progress_percent(self) -> float:
        if self.target_kcal <= 0:
            return 0.0
        return round(min(self.consumed_kcal / self.target_kcal * 100.0, 100.0), 1)

    @property
    def is_within_norm(self) -> bool:
        if self.target_kcal <= 0:
            return False
        return self.consumed_kcal <= self.target_kcal
