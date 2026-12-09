import httpx
import pytest
import respx

from app.clients.exceptions import (
    ExternalAPIError,
    ProductNotFoundError,
)
from app.clients.off_client import OpenFoodFactsClient

BASE_URL = "https://off.test"
PRODUCT_URL = f"{BASE_URL}/api/v2/product/4601234567890.json"

PRODUCT_RESPONSE = {
    "status": 1,
    "product": {
        "code": "4601234567890",
        "product_name": "Овсяные хлопья",
        "brands": "TestBrand",
        "nutriments": {
            "energy-kcal_100g": 352,
            "proteins_100g": 12.5,
            "fat_100g": 6.2,
            "carbohydrates_100g": 61.8,
        },
    },
}


@pytest.fixture
def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient()


@pytest.fixture
def off_client(http_client: httpx.AsyncClient) -> OpenFoodFactsClient:
    return OpenFoodFactsClient(
        http_client=http_client,
        base_url=BASE_URL,
        max_retries=2,
    )


@respx.mock
async def test_fetch_product_success(off_client: OpenFoodFactsClient) -> None:
    route = respx.get(PRODUCT_URL).mock(
        return_value=httpx.Response(200, json=PRODUCT_RESPONSE)
    )

    ingredient = await off_client.fetch_product("4601234567890")

    assert ingredient.name == "Овсяные хлопья"
    assert ingredient.weight_grams == 100.0
    assert ingredient.kcal_per_100g == 352.0
    assert ingredient.protein_per_100g == 12.5
    assert ingredient.fat_per_100g == 6.2
    assert ingredient.carbs_per_100g == 61.8

    request = route.calls[0].request
    assert request.headers["User-Agent"] == "CalorieBot/1.0"


@respx.mock
async def test_fetch_product_uses_russian_name_when_available(
    off_client: OpenFoodFactsClient,
) -> None:
    payload = {
        "status": 1,
        "product": {
            "product_name": "Oat flakes",
            "product_name_ru": "Овсяные хлопья",
            "nutriments": {"energy-kcal_100g": 352},
        },
    }
    respx.get(PRODUCT_URL).mock(return_value=httpx.Response(200, json=payload))

    ingredient = await off_client.fetch_product("4601234567890")
    assert ingredient.name == "Овсяные хлопья"


@respx.mock
async def test_converts_kilojoules_to_kilocalories(
    off_client: OpenFoodFactsClient,
) -> None:
    payload = {
        "status": 1,
        "product": {
            "product_name": "Продукт",
            "nutriments": {"energy_100g": 418.4},
        },
    }
    respx.get(PRODUCT_URL).mock(return_value=httpx.Response(200, json=payload))

    ingredient = await off_client.fetch_product("4601234567890")
    assert ingredient.kcal_per_100g == pytest.approx(100.0, abs=0.1)


@respx.mock
async def test_product_not_found_status_zero(
    off_client: OpenFoodFactsClient,
) -> None:
    respx.get(PRODUCT_URL).mock(
        return_value=httpx.Response(200, json={"status": 0, "status_verbose": "product not found"})
    )

    with pytest.raises(ProductNotFoundError):
        await off_client.fetch_product("4601234567890")


@respx.mock
async def test_product_not_found_http_404(
    off_client: OpenFoodFactsClient,
) -> None:
    respx.get(PRODUCT_URL).mock(return_value=httpx.Response(404))

    with pytest.raises(ProductNotFoundError):
        await off_client.fetch_product("4601234567890")


@respx.mock
async def test_network_error_raises_external_api_error(
    off_client: OpenFoodFactsClient,
) -> None:
    respx.get(PRODUCT_URL).mock(side_effect=httpx.ConnectError("connection failed"))

    with pytest.raises(ExternalAPIError):
        await off_client.fetch_product("4601234567890")


@respx.mock
async def test_timeout_raises_external_api_error(
    off_client: OpenFoodFactsClient,
) -> None:
    respx.get(PRODUCT_URL).mock(side_effect=httpx.ReadTimeout("read timeout"))

    with pytest.raises(ExternalAPIError):
        await off_client.fetch_product("4601234567890")


async def test_invalid_barcode_rejected(off_client: OpenFoodFactsClient) -> None:
    with pytest.raises(ValueError):
        await off_client.fetch_product("12ab34")


@respx.mock
async def test_retries_on_500(off_client: OpenFoodFactsClient) -> None:
    route = respx.get(PRODUCT_URL).mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(200, json=PRODUCT_RESPONSE),
        ]
    )

    ingredient = await off_client.fetch_product("4601234567890")
    assert ingredient.name == "Овсяные хлопья"
    assert route.call_count == 2


@respx.mock
async def test_missing_nutrients_default_to_zero(
    off_client: OpenFoodFactsClient,
) -> None:
    payload = {
        "status": 1,
        "product": {
            "product_name": "Вода",
            "nutriments": {},
        },
    }
    respx.get(PRODUCT_URL).mock(return_value=httpx.Response(200, json=payload))

    ingredient = await off_client.fetch_product("4601234567890")
    assert ingredient.kcal_per_100g == 0.0
    assert ingredient.protein_per_100g == 0.0
    assert ingredient.fat_per_100g == 0.0
    assert ingredient.carbs_per_100g == 0.0
