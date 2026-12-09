import argparse
import asyncio
import csv
import json
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.clients.off_client import OpenFoodFactsClient
from app.clients.vlm_client import VLMClient
from app.config import get_settings
from app.domain.models import DishAnalysis, Ingredient
from app.domain.nutrition import calculate_dish_totals
from app.services.analyzer import AnalyzerService
from app.services.image_processor import ImageProcessor

DATASET_PATH = Path(__file__).resolve().parent / "dataset.json"
REPORT_PATH: Path = Path(__file__).resolve().parent / "report.csv"


@dataclass(frozen=True)
class DishCase:
    name: str
    description: str
    weight_grams: float
    reference_kcal: float
    reference_protein: float
    reference_fat: float
    reference_carbs: float


@dataclass
class DishResult:
    case: DishCase
    predicted_kcal: float | None
    predicted_protein: float | None
    predicted_fat: float | None
    predicted_carbs: float | None
    latency_seconds: float
    is_food: bool
    error: str | None = None

    @property
    def abs_error_kcal(self) -> float | None:
        if self.predicted_kcal is None:
            return None
        return abs(self.predicted_kcal - self.case.reference_kcal)

    @property
    def rel_error_percent(self) -> float | None:
        if self.predicted_kcal is None or self.case.reference_kcal <= 0:
            return None
        return (
            abs(self.predicted_kcal - self.case.reference_kcal)
            / self.case.reference_kcal
            * 100.0
        )


@dataclass
class BenchmarkMetrics:
    total: int = 0
    successful: int = 0
    mae_kcal: float = 0.0
    mape_percent: float = 0.0
    p50_latency: float = 0.0
    p95_latency: float = 0.0
    failures: list[str] = field(default_factory=list)


def load_dataset(path: Path = DATASET_PATH) -> list[DishCase]:
    with path.open("r", encoding="utf-8") as source:
        raw = json.load(source)
    dishes = raw.get("dishes")
    if not isinstance(dishes, list) or not dishes:
        raise ValueError("Dataset must contain a non-empty 'dishes' list")
    cases: list[DishCase] = []
    for entry in dishes:
        cases.append(
            DishCase(
                name=str(entry["name"]),
                description=str(entry["description"]),
                weight_grams=float(entry["weight_grams"]),
                reference_kcal=float(entry["reference_kcal"]),
                reference_protein=float(entry["reference_protein"]),
                reference_fat=float(entry["reference_fat"]),
                reference_carbs=float(entry["reference_carbs"]),
            )
        )
    return cases


def _mock_analysis(case: DishCase, rng: random.Random) -> DishAnalysis:
    noise = rng.uniform(0.93, 1.07)
    weight = case.weight_grams

    def per_100g(total: float) -> float:
        return round(total * noise / weight * 100.0, 1) if weight > 0 else 0.0

    ingredient = Ingredient(
        name=case.name,
        weight_grams=weight,
        kcal_per_100g=min(per_100g(case.reference_kcal), 950.0),
        protein_per_100g=min(per_100g(case.reference_protein), 100.0),
        fat_per_100g=min(per_100g(case.reference_fat), 100.0),
        carbs_per_100g=min(per_100g(case.reference_carbs), 100.0),
    )
    return DishAnalysis(
        is_food=True,
        dish_name=case.name,
        confidence=0.8,
        notes=None,
        items=[ingredient],
    )


async def run_mock(cases: list[DishCase]) -> list[DishResult]:
    rng = random.Random(42)
    results: list[DishResult] = []
    for case in cases:
        started = time.perf_counter()
        analysis = _mock_analysis(case, rng)
        await asyncio.sleep(rng.uniform(0.02, 0.08))
        latency = time.perf_counter() - started
        totals = calculate_dish_totals(analysis.items)
        results.append(
            DishResult(
                case=case,
                predicted_kcal=totals.kcal,
                predicted_protein=totals.protein,
                predicted_fat=totals.fat,
                predicted_carbs=totals.carbs,
                latency_seconds=latency,
                is_food=True,
            )
        )
    return results


async def run_live(cases: list[DishCase]) -> list[DishResult]:
    settings = get_settings()
    if not settings.vlm_api_key:
        raise RuntimeError("VLM_API_KEY is not set, live benchmark is unavailable")

    timeout = httpx.Timeout(
        connect=settings.http_connect_timeout,
        read=settings.http_read_timeout,
        write=settings.http_read_timeout,
        pool=settings.http_connect_timeout,
    )
    headers = {"User-Agent": "CalorieBot/1.0"}
    results: list[DishResult] = []
    async with httpx.AsyncClient(
        timeout=timeout,
        limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        headers=headers,
    ) as http_client:
        vlm_client = VLMClient(
            http_client=http_client,
            base_url=settings.vlm_base_url,
            api_key=settings.vlm_api_key,
            model=settings.vlm_model,
            max_retries=settings.http_max_retries,
        )
        off_client = OpenFoodFactsClient(
            http_client=http_client,
            max_retries=settings.http_max_retries,
        )
        analyzer = AnalyzerService(
            vlm_client=vlm_client,
            off_client=off_client,
            image_processor=ImageProcessor(),
            cache=None,
        )
        for case in cases:
            started = time.perf_counter()
            try:
                analysis = await analyzer.analyze_text(case.description)
                latency = time.perf_counter() - started
                if not analysis.is_food or not analysis.items:
                    results.append(
                        DishResult(
                            case=case,
                            predicted_kcal=None,
                            predicted_protein=None,
                            predicted_fat=None,
                            predicted_carbs=None,
                            latency_seconds=latency,
                            is_food=False,
                            error="not recognized as food",
                        )
                    )
                    continue
                totals = calculate_dish_totals(analysis.items)
                results.append(
                    DishResult(
                        case=case,
                        predicted_kcal=totals.kcal,
                        predicted_protein=totals.protein,
                        predicted_fat=totals.fat,
                        predicted_carbs=totals.carbs,
                        latency_seconds=latency,
                        is_food=True,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - benchmark must keep going
                latency = time.perf_counter() - started
                results.append(
                    DishResult(
                        case=case,
                        predicted_kcal=None,
                        predicted_protein=None,
                        predicted_fat=None,
                        predicted_carbs=None,
                        latency_seconds=latency,
                        is_food=False,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
    return results


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * fraction
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    weight = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * weight


def compute_metrics(results: list[DishResult]) -> BenchmarkMetrics:
    successful = [r for r in results if r.predicted_kcal is not None]
    errors = [r.abs_error_kcal for r in successful if r.abs_error_kcal is not None]
    rel_errors = [
        r.rel_error_percent for r in successful if r.rel_error_percent is not None
    ]
    latencies = [r.latency_seconds for r in results]

    mae = sum(errors) / len(errors) if errors else 0.0
    mape = sum(rel_errors) / len(rel_errors) if rel_errors else 0.0

    return BenchmarkMetrics(
        total=len(results),
        successful=len(successful),
        mae_kcal=round(mae, 2),
        mape_percent=round(mape, 2),
        p50_latency=round(percentile(latencies, 0.50), 4),
        p95_latency=round(percentile(latencies, 0.95), 4),
        failures=[r.error for r in results if r.error],
    )


def print_report(results: list[DishResult], metrics: BenchmarkMetrics) -> None:
    print("=" * 96)
    print(
        f"{'Блюдо':<38} {'Эталон':>8} {'Прогноз':>9} {'Δ ккал':>8} "
        f"{'Δ %':>7} {'Время, с':>9}"
    )
    print("-" * 96)
    for result in results:
        predicted = (
            f"{result.predicted_kcal:.0f}" if result.predicted_kcal is not None else "—"
        )
        abs_error = result.abs_error_kcal
        rel_error = result.rel_error_percent
        abs_label = f"{abs_error:.1f}" if abs_error is not None else "—"
        rel_label = f"{rel_error:.1f}" if rel_error is not None else "—"
        name = result.case.name
        if len(name) > 36:
            name = name[:33] + "..."
        print(
            f"{name:<38} {result.case.reference_kcal:>8.0f} {predicted:>9} "
            f"{abs_label:>8} {rel_label:>7} {result.latency_seconds:>9.3f}"
        )
    print("=" * 96)
    print(f"Успешных распознаваний: {metrics.successful} из {metrics.total}")
    print(f"MAE (средняя абсолютная ошибка): {metrics.mae_kcal:.2f} ккал")
    print(f"MAPE (средняя относительная ошибка): {metrics.mape_percent:.2f}%")
    print(f"Латентность p50: {metrics.p50_latency:.3f} с")
    print(f"Латентность p95: {metrics.p95_latency:.3f} с")
    if metrics.failures:
        print(f"Ошибок: {len(metrics.failures)}")
        for failure in metrics.failures[:10]:
            print(f"  - {failure}")


def save_report(
    results: list[DishResult],
    metrics: BenchmarkMetrics,
    path: Path = REPORT_PATH,
) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(
            [
                "type",
                "name",
                "reference_kcal",
                "predicted_kcal",
                "abs_error_kcal",
                "rel_error_percent",
                "latency_seconds",
                "status",
            ]
        )
        for result in results:
            writer.writerow(
                [
                    "dish",
                    result.case.name,
                    f"{result.case.reference_kcal:.1f}",
                    (
                        f"{result.predicted_kcal:.1f}"
                        if result.predicted_kcal is not None
                        else ""
                    ),
                    (
                        f"{result.abs_error_kcal:.1f}"
                        if result.abs_error_kcal is not None
                        else ""
                    ),
                    (
                        f"{result.rel_error_percent:.2f}"
                        if result.rel_error_percent is not None
                        else ""
                    ),
                    f"{result.latency_seconds:.4f}",
                    "ok" if result.predicted_kcal is not None else "failed",
                ]
            )
        writer.writerow(
            ["summary", "successful", metrics.successful, metrics.total, "", "", "", ""]
        )
        writer.writerow(["summary", "MAE_kcal", f"{metrics.mae_kcal:.2f}", "", "", "", "", ""])
        writer.writerow(
            ["summary", "MAPE_percent", f"{metrics.mape_percent:.2f}", "", "", "", "", ""]
        )
        writer.writerow(
            ["summary", "p50_latency_sec", f"{metrics.p50_latency:.4f}", "", "", "", "", ""]
        )
        writer.writerow(
            ["summary", "p95_latency_sec", f"{metrics.p95_latency:.4f}", "", "", "", "", ""]
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark meal analysis quality and latency."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--mock",
        action="store_true",
        help="Simulate VLM responses without network calls.",
    )
    mode.add_argument(
        "--live",
        action="store_true",
        help="Call the real AnalyzerService (caching disabled, spends tokens).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

    cases = load_dataset()
    if len(cases) != 20:
        print(f"Внимание: в датасете {len(cases)} блюд вместо 20")

    if args.mock:
        results = asyncio.run(run_mock(cases))
    else:
        try:
            results = asyncio.run(run_live(cases))
        except RuntimeError as exc:
            print(f"Ошибка запуска live-бенчмарка: {exc}")
            return 1

    metrics = compute_metrics(results)
    print_report(results, metrics)
    save_report(results, metrics)
    print(f"Отчёт сохранён: {REPORT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
