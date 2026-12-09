from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.clients.exceptions import (
    ExternalAPIError,
    InvalidModelResponseError,
    ProductNotFoundError,
    is_retryable_exception,
)
from app.domain.models import Ingredient
from app.domain.nutrition import MAX_KCAL_PER_100G

DEFAULT_BASE_URL = "https://world.openfoodfacts.org"
DEFAULT_USER_AGENT = "CalorieBot/1.0"
KJ_TO_KCAL = 4.184


class OpenFoodFactsClient:
    def __init__(
        self,
        http_client: httpx.AsyncClient,
        base_url: str = DEFAULT_BASE_URL,
        max_retries: int = 3,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._http = http_client
        self._base_url = base_url.rstrip("/")
        self._max_retries = max(max_retries, 1)
        self._user_agent = user_agent

    async def fetch_product(self, barcode: str) -> Ingredient:
        code = barcode.strip()
        if not code.isdigit():
            raise ValueError("Barcode must contain digits only")

        url = f"{self._base_url}/api/v2/product/{code}.json"
        headers = {"User-Agent": self._user_agent}

        body: dict[str, Any] | None = None
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._max_retries),
                wait=wait_exponential_jitter(multiplier=0.5, max=8.0, jitter=0.3),
                retry=retry_if_exception(is_retryable_exception),
                reraise=True,
            ):
                with attempt:
                    response = await self._http.get(url, headers=headers)
                    self._raise_for_status(response, code)
                    body = response.json()
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            raise ExternalAPIError(
                "Open Food Facts API is temporarily unavailable (network error)"
            ) from exc
        except ValueError as exc:
            raise InvalidModelResponseError(
                "Open Food Facts response is not valid JSON"
            ) from exc

        if body is None:
            raise InvalidModelResponseError("Open Food Facts returned an empty response")
        return self._parse_product(body, code)

    @staticmethod
    def _raise_for_status(response: httpx.Response, code: str) -> None:
        if response.status_code == 404:
            raise ProductNotFoundError(f"Product {code} was not found")
        if response.status_code == 429:
            raise ExternalAPIError(
                "Open Food Facts rate limit exceeded", status_code=429
            )
        if response.status_code >= 400:
            raise ExternalAPIError(
                f"Open Food Facts responded with HTTP {response.status_code}",
                status_code=response.status_code,
            )

    @classmethod
    def _parse_product(cls, body: dict[str, Any], code: str) -> Ingredient:
        status = body.get("status")
        product = body.get("product")
        if status == 0 or not isinstance(product, dict):
            raise ProductNotFoundError(f"Product {code} was not found")

        name = cls._extract_name(product, code)
        nutriments = product.get("nutriments")
        if not isinstance(nutriments, dict):
            raise InvalidModelResponseError(
                f"Product {code} has no nutrition data"
            )

        kcal = cls._extract_kcal(nutriments)
        if kcal > MAX_KCAL_PER_100G:
            raise InvalidModelResponseError(
                f"Product {code} has unrealistic calorie values"
            )

        return Ingredient(
            name=name,
            weight_grams=100.0,
            kcal_per_100g=round(max(kcal, 0.0), 1),
            protein_per_100g=round(cls._extract_macro(nutriments, "proteins"), 1),
            fat_per_100g=round(cls._extract_macro(nutriments, "fat"), 1),
            carbs_per_100g=round(
                cls._extract_macro(nutriments, "carbohydrates"), 1
            ),
        )

    @staticmethod
    def _extract_name(product: dict[str, Any], code: str) -> str:
        for key in ("product_name_ru", "product_name", "generic_name"):
            value = product.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
        brand = product.get("brands")
        if isinstance(brand, str) and brand.strip():
            return brand.strip().split(",")[0][:200]
        return f"Продукт {code}"

    @staticmethod
    def _extract_kcal(nutriments: dict[str, Any]) -> float:
        kcal_raw = nutriments.get("energy-kcal_100g")
        kcal = OpenFoodFactsClient._to_float(kcal_raw)
        if kcal is not None:
            return kcal
        kj_raw = nutriments.get("energy_100g")
        kj = OpenFoodFactsClient._to_float(kj_raw)
        if kj is not None:
            return kj / KJ_TO_KCAL
        return 0.0

    @staticmethod
    def _extract_macro(nutriments: dict[str, Any], key: str) -> float:
        value = OpenFoodFactsClient._to_float(nutriments.get(f"{key}_100g"))
        if value is None or value < 0:
            return 0.0
        return value

    @staticmethod
    def _to_float(value: Any) -> float | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.replace(",", ".").strip())
            except ValueError:
                return None
        return None
