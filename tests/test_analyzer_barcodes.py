import httpx
import pytest
import respx

from app.clients.exceptions import ProductNotFoundError
from app.clients.off_client import OpenFoodFactsClient
from app.clients.vlm_client import VLMClient
from app.domain.models import DishAnalysis, Ingredient
from app.services.analyzer import AnalyzerService, parse_barcode_input

OFF_BASE_URL = "https://off.test"
CODE_A = "4601234567890"
CODE_B = "4810557002015"
CODE_MISSING = "4623720837099"


def product_url(code: str) -> str:
    return f"{OFF_BASE_URL}/api/v2/product/{code}.json"


def product_payload(
    name: str,
    kcal: float = 250,
    protein: float = 10,
    fat: float = 5,
    carbs: float = 30,
) -> dict[str, object]:
    return {
        "status": 1,
        "product": {
            "product_name": name,
            "nutriments": {
                "energy-kcal_100g": kcal,
                "proteins_100g": protein,
                "fat_100g": fat,
                "carbohydrates_100g": carbs,
            },
        },
    }


def build_analyzer(http_client: httpx.AsyncClient) -> AnalyzerService:
    vlm_client = VLMClient(
        http_client=http_client,
        base_url="https://vlm.test/api/v1",
        api_key="test-key",
        model="test-model",
    )
    off_client = OpenFoodFactsClient(
        http_client=http_client,
        base_url=OFF_BASE_URL,
        max_retries=1,
    )
    return AnalyzerService(
        vlm_client=vlm_client,
        off_client=off_client,
        cache=None,
    )


def test_parse_single_barcode_default_weight() -> None:
    assert parse_barcode_input("4601234567890") == [(CODE_A, 100.0)]


def test_parse_weight_after_colon() -> None:
    result = parse_barcode_input(
        f"{CODE_A}:150 {CODE_B}:50 {CODE_MISSING}"
    )
    assert result == [
        (CODE_A, 150.0),
        (CODE_B, 50.0),
        (CODE_MISSING, 100.0),
    ]


def test_parse_accepts_commas_and_newlines() -> None:
    raw = f"{CODE_A}:150,\n{CODE_B} {CODE_MISSING}:75\n"
    assert parse_barcode_input(raw) == [
        (CODE_A, 150.0),
        (CODE_B, 100.0),
        (CODE_MISSING, 75.0),
    ]


def test_parse_merges_duplicate_barcodes() -> None:
    result = parse_barcode_input(f"{CODE_A}:100,{CODE_B} {CODE_A}:50")
    assert result == [(CODE_A, 150.0), (CODE_B, 100.0)]


@pytest.mark.parametrize("raw", ["", "   ", ",\n "])
def test_parse_rejects_empty_input(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_barcode_input(raw)


@pytest.mark.parametrize("code", ["12345678", "4601234567890", "12345678901234"])
def test_parse_accepts_valid_code_lengths(code: str) -> None:
    assert parse_barcode_input(code) == [(code, 100.0)]


@pytest.mark.parametrize(
    "raw",
    [
        "abcdefgh",
        "1234567",  # too short
        "123456789012345",  # too long
        "4601234567890:0",
        "4601234567890:-10",
        "4601234567890:5001",
        "4601234567890:abc",
        "4601234567890:10:20",
    ],
)
def test_parse_rejects_invalid_tokens(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_barcode_input(raw)


def test_parse_rejects_more_than_ten_barcodes() -> None:
    raw = " ".join(str(10000000 + index) for index in range(11))
    with pytest.raises(ValueError):
        parse_barcode_input(raw)


def test_parse_allows_exactly_ten_barcodes() -> None:
    codes = [str(10000000 + index) for index in range(10)]
    result = parse_barcode_input(" ".join(codes))
    assert len(result) == 10


@respx.mock
async def test_analyze_barcodes_all_found() -> None:
    respx.get(product_url(CODE_A)).mock(
        return_value=httpx.Response(200, json=product_payload("Сыр", kcal=350))
    )
    respx.get(product_url(CODE_B)).mock(
        return_value=httpx.Response(200, json=product_payload("Молоко", kcal=60))
    )

    async with httpx.AsyncClient() as http_client:
        analyzer = build_analyzer(http_client)
        analysis = await analyzer.analyze_barcodes(
            [(CODE_A, 150.0), (CODE_B, 200.0)]
        )

    assert analysis.is_food is True
    assert analysis.dish_name == "Набор продуктов (2 шт.)"
    assert analysis.notes is None
    assert [item.name for item in analysis.items] == ["Сыр", "Молоко"]
    assert [item.weight_grams for item in analysis.items] == [150.0, 200.0]
    assert analysis.items[0].kcal_per_100g == 350.0


@respx.mock
async def test_analyze_barcodes_partial_success() -> None:
    respx.get(product_url(CODE_A)).mock(
        return_value=httpx.Response(200, json=product_payload("Сыр", kcal=350))
    )
    respx.get(product_url(CODE_MISSING)).mock(
        return_value=httpx.Response(
            200, json={"status": 0, "status_verbose": "product not found"}
        )
    )

    async with httpx.AsyncClient() as http_client:
        analyzer = build_analyzer(http_client)
        analysis = await analyzer.analyze_barcodes(
            [(CODE_A, 150.0), (CODE_MISSING, 100.0)]
        )

    assert analysis.dish_name == "Сыр"
    assert len(analysis.items) == 1
    assert analysis.items[0].weight_grams == 150.0
    assert analysis.notes is not None
    assert CODE_MISSING in analysis.notes


@respx.mock
async def test_analyze_barcodes_single_product_uses_its_name() -> None:
    respx.get(product_url(CODE_A)).mock(
        return_value=httpx.Response(200, json=product_payload("Сыр", kcal=350))
    )

    async with httpx.AsyncClient() as http_client:
        analyzer = build_analyzer(http_client)
        analysis = await analyzer.analyze_barcodes([(CODE_A, 100.0)])

    assert analysis.dish_name == "Сыр"
    assert analysis.notes is None


@respx.mock
async def test_analyze_barcodes_all_missing_raises() -> None:
    respx.get(product_url(CODE_A)).mock(
        return_value=httpx.Response(200, json={"status": 0})
    )
    respx.get(product_url(CODE_MISSING)).mock(return_value=httpx.Response(404))

    async with httpx.AsyncClient() as http_client:
        analyzer = build_analyzer(http_client)
        with pytest.raises(ProductNotFoundError):
            await analyzer.analyze_barcodes(
                [(CODE_A, 100.0), (CODE_MISSING, 100.0)]
            )


class FakeCache:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, cache_key: str, ttl_days: int = 7) -> str | None:
        return self.data.get(cache_key)

    async def set(self, cache_key: str, payload_json: str) -> None:
        self.data[cache_key] = payload_json


@respx.mock
async def test_analyze_barcodes_uses_cache_without_http() -> None:
    cached_ingredient = Ingredient(
        name="Сыр",
        weight_grams=100.0,
        kcal_per_100g=350.0,
        protein_per_100g=25.0,
        fat_per_100g=27.0,
        carbs_per_100g=2.0,
    )
    cache = FakeCache()
    cache.data[f"barcode:{CODE_A}"] = DishAnalysis(
        is_food=True,
        dish_name="Сыр",
        confidence=1.0,
        notes=None,
        items=[cached_ingredient],
    ).model_dump_json()
    route = respx.get(product_url(CODE_A)).mock(
        return_value=httpx.Response(200, json=product_payload("Сыр"))
    )

    async with httpx.AsyncClient() as http_client:
        vlm_client = VLMClient(
            http_client=http_client,
            base_url="https://vlm.test/api/v1",
            api_key="test-key",
            model="test-model",
        )
        off_client = OpenFoodFactsClient(
            http_client=http_client, base_url=OFF_BASE_URL, max_retries=1
        )
        analyzer = AnalyzerService(
            vlm_client=vlm_client,
            off_client=off_client,
            cache=cache,  # type: ignore[arg-type]
        )
        analysis = await analyzer.analyze_barcodes([(CODE_A, 150.0)])

    assert route.call_count == 0
    assert analysis.items[0].weight_grams == 150.0
    assert analysis.items[0].kcal_per_100g == 350.0


@respx.mock
async def test_analyze_barcodes_merges_duplicates_without_extra_requests() -> None:
    route = respx.get(product_url(CODE_A)).mock(
        return_value=httpx.Response(200, json=product_payload("Сыр"))
    )

    async with httpx.AsyncClient() as http_client:
        analyzer = build_analyzer(http_client)
        analysis = await analyzer.analyze_barcodes(
            [(CODE_A, 100.0), (CODE_A, 50.0)]
        )

    assert len(analysis.items) == 1
    assert analysis.items[0].weight_grams == 150.0
    assert route.call_count == 1
