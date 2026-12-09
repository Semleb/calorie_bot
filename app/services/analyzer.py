import asyncio
import re

from app.clients.exceptions import InvalidModelResponseError, ProductNotFoundError
from app.clients.off_client import OpenFoodFactsClient
from app.clients.vlm_client import VLMClient
from app.db.repositories import CacheRepository
from app.domain.models import DishAnalysis, Ingredient
from app.domain.nutrition import normalize_dish_analysis
from app.services.image_processor import ImageProcessor

SOURCE_PHOTO = "photo"
SOURCE_TEXT = "text"
SOURCE_BARCODE = "barcode"

_WHITESPACE_RE = re.compile(r"\s+")
_BARCODE_SPLIT_RE = re.compile(r"[,\s]+")

MAX_BARCODES_PER_REQUEST = 10
MAX_BARCODE_WEIGHT = 5000.0
DEFAULT_BARCODE_WEIGHT = 100.0
MIN_BARCODE_LENGTH = 8
MAX_BARCODE_LENGTH = 14
BARCODE_FETCH_CONCURRENCY = 5


def _parse_barcode_token(token: str) -> tuple[str, float]:
    if token.count(":") > 1:
        raise ValueError(
            "Неверный формат: используйте «штрихкод» или «штрихкод:вес»."
        )

    if ":" in token:
        code_part, weight_part = token.split(":", 1)
    else:
        code_part, weight_part = token, ""

    code = code_part.strip()
    if not code.isdigit():
        raise ValueError("Штрихкод должен состоять только из цифр.")
    if not MIN_BARCODE_LENGTH <= len(code) <= MAX_BARCODE_LENGTH:
        raise ValueError(
            f"Штрихкод должен содержать от {MIN_BARCODE_LENGTH} "
            f"до {MAX_BARCODE_LENGTH} цифр."
        )

    if not weight_part:
        return code, DEFAULT_BARCODE_WEIGHT

    try:
        weight = float(weight_part.strip())
    except ValueError as exc:
        raise ValueError(
            "Вес должен быть числом, например «4601234567890:150»."
        ) from exc
    if not 0.0 < weight <= MAX_BARCODE_WEIGHT:
        raise ValueError(
            f"Вес должен быть больше 0 и не превышать {MAX_BARCODE_WEIGHT:.0f} г."
        )
    return code, round(weight, 1)


def parse_barcode_input(raw: str) -> list[tuple[str, float]]:
    tokens = [token for token in _BARCODE_SPLIT_RE.split(raw.strip()) if token]
    if not tokens:
        raise ValueError(
            "Укажите хотя бы один штрихкод, например: "
            "/barcode 4601234567890:150 4810557002015:50"
        )
    if len(tokens) > MAX_BARCODES_PER_REQUEST:
        raise ValueError(
            f"За один раз можно указать не больше "
            f"{MAX_BARCODES_PER_REQUEST} штрихкодов."
        )

    merged: dict[str, float] = {}
    for token in tokens:
        code, weight = _parse_barcode_token(token)
        merged[code] = round(merged.get(code, 0.0) + weight, 1)
        if merged[code] > MAX_BARCODE_WEIGHT:
            raise ValueError(
                f"Суммарный вес для штрихкода {code} не должен превышать "
                f"{MAX_BARCODE_WEIGHT:.0f} г."
            )
    return list(merged.items())


def _merge_barcode_items(
    items: list[tuple[str, float]],
) -> dict[str, float]:
    if not items:
        raise ValueError("Список штрихкодов пуст.")
    merged: dict[str, float] = {}
    for code, weight in items:
        merged[code] = round(merged.get(code, 0.0) + weight, 1)
        if merged[code] > MAX_BARCODE_WEIGHT:
            raise ValueError(
                f"Суммарный вес для штрихкода {code} не должен превышать "
                f"{MAX_BARCODE_WEIGHT:.0f} г."
            )
    return merged


def _scaled_ingredient(base: Ingredient, weight_grams: float) -> Ingredient:
    return base.model_copy(update={"weight_grams": weight_grams})


class AnalyzerService:
    def __init__(
        self,
        vlm_client: VLMClient,
        off_client: OpenFoodFactsClient,
        image_processor: ImageProcessor | None = None,
        cache: CacheRepository | None = None,
        cache_ttl_days: int = 7,
    ) -> None:
        self._vlm = vlm_client
        self._off = off_client
        self._image_processor = image_processor or ImageProcessor()
        self._cache = cache
        self._cache_ttl_days = cache_ttl_days

    @property
    def image_processor(self) -> ImageProcessor:
        return self._image_processor

    async def analyze_photo(
        self,
        image_bytes: bytes,
        hint: str | None = None,
    ) -> DishAnalysis:
        processed = self._image_processor.process(image_bytes)
        try:
            analysis = await self._vlm.analyze_photo(
                processed.base64_data,
                hint=hint,
                mime_type=processed.mime_type,
            )
            return self._normalize(analysis)
        except InvalidModelResponseError:
            raise
        except ValueError as exc:
            raise InvalidModelResponseError(str(exc)) from exc

    async def analyze_text(self, text: str) -> DishAnalysis:
        normalized = self.normalize_text(text)
        if not normalized:
            raise ValueError("Text description is empty")

        cache_key = f"text:{normalized}"
        cached = await self._cache_get(cache_key)
        if cached is not None:
            return cached

        try:
            analysis = await self._vlm.analyze_text(normalized)
            analysis = self._normalize(analysis)
        except InvalidModelResponseError:
            raise
        except ValueError as exc:
            raise InvalidModelResponseError(str(exc)) from exc

        await self._cache_set(cache_key, analysis)
        return analysis

    async def analyze_barcode(self, barcode: str) -> DishAnalysis:
        code = barcode.strip()
        if not code.isdigit():
            raise ValueError("Barcode must contain digits only")
        return await self.analyze_barcodes([(code, DEFAULT_BARCODE_WEIGHT)])

    async def analyze_barcodes(
        self,
        items: list[tuple[str, float]],
    ) -> DishAnalysis:
        merged = _merge_barcode_items(items)

        resolved: dict[str, Ingredient] = {}
        missing: dict[str, float] = {}
        for code, weight in merged.items():
            cached = await self._cache_get(f"barcode:{code}")
            if cached is not None and cached.items:
                resolved[code] = _scaled_ingredient(cached.items[0], weight)
            else:
                missing[code] = weight

        if missing:
            semaphore = asyncio.Semaphore(BARCODE_FETCH_CONCURRENCY)

            async def fetch(code: str) -> Ingredient:
                async with semaphore:
                    return await self._off.fetch_product(code)

            results = await asyncio.gather(
                *(fetch(code) for code in missing),
                return_exceptions=True,
            )

            for code, result in zip(missing, results):
                if isinstance(result, BaseException):
                    continue
                resolved[code] = _scaled_ingredient(result, missing[code])
                await self._cache_set(
                    f"barcode:{code}",
                    DishAnalysis(
                        is_food=True,
                        dish_name=result.name,
                        confidence=1.0,
                        notes=None,
                        items=[result],
                    ),
                )

        if not resolved:
            raise ProductNotFoundError(
                "Ни один продукт не найден в базе Open Food Facts"
            )

        found_codes = [code for code in merged if code in resolved]
        ingredients = [resolved[code] for code in found_codes]
        failed_codes = [code for code in merged if code not in resolved]

        if len(ingredients) == 1:
            dish_name = ingredients[0].name
        else:
            dish_name = f"Набор продуктов ({len(ingredients)} шт.)"
        notes = None
        if failed_codes:
            notes = "Не найдены в базе: " + ", ".join(failed_codes)

        analysis = DishAnalysis(
            is_food=True,
            dish_name=dish_name[:200],
            confidence=1.0,
            notes=notes,
            items=ingredients,
        )
        return self._normalize(analysis)

    @staticmethod
    def normalize_text(text: str) -> str:
        return _WHITESPACE_RE.sub(" ", text.strip().lower())

    @staticmethod
    def _normalize(analysis: DishAnalysis) -> DishAnalysis:
        try:
            return normalize_dish_analysis(analysis)
        except ValueError as exc:
            raise InvalidModelResponseError(str(exc)) from exc

    async def _cache_get(self, cache_key: str) -> DishAnalysis | None:
        if self._cache is None:
            return None
        payload = await self._cache.get(cache_key, ttl_days=self._cache_ttl_days)
        if payload is None:
            return None
        try:
            return DishAnalysis.model_validate_json(payload)
        except ValueError:
            return None

    async def _cache_set(self, cache_key: str, analysis: DishAnalysis) -> None:
        if self._cache is None:
            return
        await self._cache.set(cache_key, analysis.model_dump_json())
