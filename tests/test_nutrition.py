import pytest
from pydantic import ValidationError

from app.domain.models import DishAnalysis, Ingredient
from app.domain.nutrition import (
    ACTIVITY_LEVELS,
    GOALS,
    calculate_bmr,
    calculate_daily_norm,
    calculate_dish_totals,
    calculate_ingredient_totals,
    normalize_dish_analysis,
    recalculate_ingredient,
)


def test_bmr_male_mifflin_st_jeor() -> None:
    assert calculate_bmr("male", age=30, height_cm=180.0, weight_kg=80.0) == 1780.0


def test_bmr_female_mifflin_st_jeor() -> None:
    assert calculate_bmr("female", age=30, height_cm=180.0, weight_kg=80.0) == 1614.0


def test_bmr_rejects_unknown_gender() -> None:
    with pytest.raises(ValueError):
        calculate_bmr("other", age=30, height_cm=180.0, weight_kg=80.0)


@pytest.mark.parametrize("goal", list(GOALS))
@pytest.mark.parametrize("activity", list(ACTIVITY_LEVELS))
def test_daily_norm_matches_formula(activity: str, goal: str) -> None:
    gender = "male"
    age = 30
    height = 180.0
    weight = 80.0
    norm = calculate_daily_norm(gender, age, height, weight, activity, goal)

    bmr = calculate_bmr(gender, age, height, weight)
    expected_kcal = round(bmr * ACTIVITY_LEVELS[activity] * GOALS[goal])
    assert norm.kcal == expected_kcal
    assert norm.protein > 0
    assert norm.fat > 0
    assert norm.carbs > 0


def test_goal_multipliers_are_ordered() -> None:
    lose = calculate_daily_norm("male", 30, 180.0, 80.0, "moderate", "lose")
    maintain = calculate_daily_norm("male", 30, 180.0, 80.0, "moderate", "maintain")
    gain = calculate_daily_norm("male", 30, 180.0, 80.0, "moderate", "gain")
    assert lose.kcal < maintain.kcal < gain.kcal


def test_daily_norm_female_lower_than_male() -> None:
    male = calculate_daily_norm("male", 30, 180.0, 80.0, "sedentary", "maintain")
    female = calculate_daily_norm("female", 30, 180.0, 80.0, "sedentary", "maintain")
    assert female.kcal < male.kcal


def test_daily_norm_rejects_unknown_activity_or_goal() -> None:
    with pytest.raises(ValueError):
        calculate_daily_norm("male", 30, 180.0, 80.0, "unknown", "maintain")
    with pytest.raises(ValueError):
        calculate_daily_norm("male", 30, 180.0, 80.0, "sedentary", "unknown")


def test_ingredient_totals_scale_by_weight() -> None:
    chicken = Ingredient(
        name="Куриная грудка",
        weight_grams=150.0,
        kcal_per_100g=165.0,
        protein_per_100g=31.0,
        fat_per_100g=3.6,
        carbs_per_100g=0.0,
    )
    totals = calculate_ingredient_totals(chicken)
    assert totals.kcal == 247.5
    assert totals.protein == 46.5
    assert totals.fat == 5.4
    assert totals.carbs == 0.0


def test_dish_totals_sum_all_items() -> None:
    rice = Ingredient(
        name="Рис",
        weight_grams=200.0,
        kcal_per_100g=130.0,
        protein_per_100g=2.7,
        fat_per_100g=0.3,
        carbs_per_100g=28.0,
    )
    egg = Ingredient(
        name="Яйцо",
        weight_grams=100.0,
        kcal_per_100g=155.0,
        protein_per_100g=13.0,
        fat_per_100g=11.0,
        carbs_per_100g=1.1,
    )
    totals = calculate_dish_totals([rice, egg])
    assert totals.kcal == pytest.approx(260.0 + 155.0)
    assert totals.protein == pytest.approx(5.4 + 13.0)


def test_recalculate_ingredient_changes_totals() -> None:
    ingredient = Ingredient(
        name="Овсянка",
        weight_grams=100.0,
        kcal_per_100g=350.0,
        protein_per_100g=12.0,
        fat_per_100g=6.0,
        carbs_per_100g=60.0,
    )
    before = calculate_ingredient_totals(ingredient)
    updated = recalculate_ingredient(ingredient, 200.0)
    after = calculate_ingredient_totals(updated)

    assert updated.weight_grams == 200.0
    assert updated.kcal_per_100g == ingredient.kcal_per_100g
    assert after.kcal == pytest.approx(before.kcal * 2)


def test_remove_ingredient_decreases_totals() -> None:
    items = [
        Ingredient(
            name="A",
            weight_grams=100.0,
            kcal_per_100g=100.0,
            protein_per_100g=10.0,
            fat_per_100g=5.0,
            carbs_per_100g=5.0,
        ),
        Ingredient(
            name="B",
            weight_grams=100.0,
            kcal_per_100g=200.0,
            protein_per_100g=20.0,
            fat_per_100g=10.0,
            carbs_per_100g=10.0,
        ),
    ]
    full = calculate_dish_totals(items)
    without_b = calculate_dish_totals(items[:1])
    assert without_b.kcal == pytest.approx(full.kcal - 200.0)
    assert without_b.protein == pytest.approx(full.protein - 20.0)


def test_recalculate_ingredient_rejects_bad_weight() -> None:
    ingredient = Ingredient(
        name="Сыр",
        weight_grams=50.0,
        kcal_per_100g=400.0,
        protein_per_100g=25.0,
        fat_per_100g=30.0,
        carbs_per_100g=2.0,
    )
    with pytest.raises(ValueError):
        recalculate_ingredient(ingredient, 0.0)
    with pytest.raises(ValueError):
        recalculate_ingredient(ingredient, 6000.0)


def test_ingredient_rejects_unrealistic_values() -> None:
    with pytest.raises(ValidationError):
        Ingredient(
            name="Уголь",
            weight_grams=100.0,
            kcal_per_100g=2000.0,
            protein_per_100g=0.0,
            fat_per_100g=0.0,
            carbs_per_100g=0.0,
        )
    with pytest.raises(ValidationError):
        Ingredient(
            name="Гигант",
            weight_grams=9999.0,
            kcal_per_100g=100.0,
            protein_per_100g=0.0,
            fat_per_100g=0.0,
            carbs_per_100g=0.0,
        )
    with pytest.raises(ValidationError):
        Ingredient(
            name="  ",
            weight_grams=100.0,
            kcal_per_100g=100.0,
            protein_per_100g=0.0,
            fat_per_100g=0.0,
            carbs_per_100g=0.0,
        )


def test_normalize_dish_analysis_drops_items_for_non_food() -> None:
    analysis = DishAnalysis(
        is_food=False,
        dish_name="Кот",
        confidence=0.9,
        notes="На фото кот",
        items=[
            Ingredient(
                name="Кот",
                weight_grams=100.0,
                kcal_per_100g=100.0,
                protein_per_100g=10.0,
                fat_per_100g=5.0,
                carbs_per_100g=1.0,
            )
        ],
    )
    normalized = normalize_dish_analysis(analysis)
    assert normalized.is_food is False
    assert normalized.items == []


def test_normalize_dish_analysis_rejects_food_without_items() -> None:
    analysis = DishAnalysis(is_food=True, dish_name="Борщ", confidence=0.8, items=[])
    with pytest.raises(ValueError):
        normalize_dish_analysis(analysis)


def test_normalize_dish_analysis_clamps_confidence_and_rounds() -> None:
    analysis = DishAnalysis(
        is_food=True,
        dish_name="  Салат  ",
        confidence=0.8567,
        notes=None,
        items=[
            Ingredient(
                name=" Огурец ",
                weight_grams=123.456,
                kcal_per_100g=15.04,
                protein_per_100g=0.65,
                fat_per_100g=0.11,
                carbs_per_100g=3.63,
            )
        ],
    )
    normalized = normalize_dish_analysis(analysis)
    assert normalized.dish_name == "Салат"
    assert normalized.confidence == 0.86
    assert normalized.items[0].name == "Огурец"
    assert normalized.items[0].weight_grams == 123.5
    assert normalized.items[0].kcal_per_100g == 15.0
