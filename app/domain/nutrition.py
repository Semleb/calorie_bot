from app.domain.models import DailyNorm, DishAnalysis, Ingredient, NutritionTotals

ACTIVITY_LEVELS: dict[str, float] = {
    "sedentary": 1.2,
    "light": 1.375,
    "moderate": 1.55,
    "active": 1.725,
    "very_active": 1.9,
}

GOALS: dict[str, float] = {
    "lose": 0.85,
    "maintain": 1.0,
    "gain": 1.15,
}

PROTEIN_PER_KG: dict[str, float] = {
    "lose": 1.8,
    "maintain": 1.6,
    "gain": 1.8,
}

FAT_KCAL_SHARE = 0.25
KCAL_PER_GRAM_PROTEIN = 4.0
KCAL_PER_GRAM_FAT = 9.0
KCAL_PER_GRAM_CARBS = 4.0

MAX_KCAL_PER_100G = 950.0
MAX_WEIGHT_GRAMS = 5000.0


def calculate_bmr(
    gender: str,
    age: int,
    height_cm: float,
    weight_kg: float,
) -> float:
    if gender not in ("male", "female"):
        raise ValueError(f"unsupported gender: {gender!r}")
    if age <= 0:
        raise ValueError("age must be positive")
    if height_cm <= 0:
        raise ValueError("height_cm must be positive")
    if weight_kg <= 0:
        raise ValueError("weight_kg must be positive")

    base = 10.0 * weight_kg + 6.25 * height_cm - 5.0 * age
    if gender == "male":
        return round(base + 5.0, 2)
    return round(base - 161.0, 2)


def calculate_daily_norm(
    gender: str,
    age: int,
    height_cm: float,
    weight_kg: float,
    activity_level: str,
    goal: str,
) -> DailyNorm:
    if activity_level not in ACTIVITY_LEVELS:
        raise ValueError(f"unsupported activity level: {activity_level!r}")
    if goal not in GOALS:
        raise ValueError(f"unsupported goal: {goal!r}")

    bmr = calculate_bmr(gender, age, height_cm, weight_kg)
    tdee = bmr * ACTIVITY_LEVELS[activity_level] * GOALS[goal]
    kcal = max(int(round(tdee)), 0)

    protein_grams = PROTEIN_PER_KG[goal] * weight_kg
    protein = int(round(protein_grams))
    fat_grams = kcal * FAT_KCAL_SHARE / KCAL_PER_GRAM_FAT
    fat = int(round(fat_grams))
    remaining_kcal = kcal - protein * KCAL_PER_GRAM_PROTEIN - fat * KCAL_PER_GRAM_FAT
    carbs = int(round(max(remaining_kcal, 0.0) / KCAL_PER_GRAM_CARBS))

    return DailyNorm(kcal=kcal, protein=protein, fat=fat, carbs=carbs)


def calculate_ingredient_totals(ingredient: Ingredient) -> NutritionTotals:
    factor = ingredient.weight_grams / 100.0
    return NutritionTotals(
        kcal=round(ingredient.kcal_per_100g * factor, 1),
        protein=round(ingredient.protein_per_100g * factor, 1),
        fat=round(ingredient.fat_per_100g * factor, 1),
        carbs=round(ingredient.carbs_per_100g * factor, 1),
    )


def calculate_dish_totals(items: list[Ingredient]) -> NutritionTotals:
    total_kcal = 0.0
    total_protein = 0.0
    total_fat = 0.0
    total_carbs = 0.0
    for ingredient in items:
        totals = calculate_ingredient_totals(ingredient)
        total_kcal += totals.kcal
        total_protein += totals.protein
        total_fat += totals.fat
        total_carbs += totals.carbs
    return NutritionTotals(
        kcal=round(total_kcal, 1),
        protein=round(total_protein, 1),
        fat=round(total_fat, 1),
        carbs=round(total_carbs, 1),
    )


def recalculate_ingredient(ingredient: Ingredient, new_weight_grams: float) -> Ingredient:
    if new_weight_grams <= 0:
        raise ValueError("weight must be positive")
    if new_weight_grams > MAX_WEIGHT_GRAMS:
        raise ValueError("weight is too large")
    return ingredient.model_copy(update={"weight_grams": float(new_weight_grams)})


def normalize_dish_analysis(analysis: DishAnalysis) -> DishAnalysis:
    for ingredient in analysis.items:
        if ingredient.weight_grams <= 0 or ingredient.weight_grams > MAX_WEIGHT_GRAMS:
            raise ValueError(f"inadequate ingredient weight: {ingredient.weight_grams}")
        if ingredient.kcal_per_100g < 0 or ingredient.kcal_per_100g > MAX_KCAL_PER_100G:
            raise ValueError(f"inadequate kcal per 100g: {ingredient.kcal_per_100g}")

    normalized_items = [
        ingredient.model_copy(
            update={
                "name": ingredient.name.strip(),
                "weight_grams": round(ingredient.weight_grams, 1),
                "kcal_per_100g": round(ingredient.kcal_per_100g, 1),
                "protein_per_100g": round(ingredient.protein_per_100g, 1),
                "fat_per_100g": round(ingredient.fat_per_100g, 1),
                "carbs_per_100g": round(ingredient.carbs_per_100g, 1),
            }
        )
        for ingredient in analysis.items
        if ingredient.name.strip()
    ]

    if analysis.is_food and not normalized_items:
        raise ValueError("dish is marked as food but contains no ingredients")

    if not analysis.is_food:
        normalized_items = []

    dish_name = analysis.dish_name.strip()
    if analysis.is_food and not dish_name:
        dish_name = "Блюдо"
    return analysis.model_copy(
        update={
            "dish_name": dish_name,
            "confidence": round(min(max(analysis.confidence, 0.0), 1.0), 2),
            "items": normalized_items,
        }
    )
