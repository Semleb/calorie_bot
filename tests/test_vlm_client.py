import json

import httpx
import pytest
import respx

from app.clients.exceptions import (
    ExternalAPIError,
    InvalidModelResponseError,
    RateLimitError,
)
from app.clients.vlm_client import VLMClient

BASE_URL = "https://vlm.test/api/v1"
CHAT_URL = f"{BASE_URL}/chat/completions"

VALID_ANALYSIS = {
    "is_food": True,
    "dish_name": "Гречка с курицей",
    "confidence": 0.87,
    "notes": "Учтено масло при жарке",
    "items": [
        {
            "name": "Гречка отварная",
            "weight_grams": 200,
            "kcal_per_100g": 110,
            "protein_per_100g": 4.2,
            "fat_per_100g": 1.1,
            "carbs_per_100g": 20.7,
        },
        {
            "name": "Куриная грудка",
            "weight_grams": 150,
            "kcal_per_100g": 165,
            "protein_per_100g": 31,
            "fat_per_100g": 3.6,
            "carbs_per_100g": 0,
        },
    ],
}

NOT_FOOD_ANALYSIS = {
    "is_food": False,
    "dish_name": "",
    "confidence": 0.95,
    "notes": "На фото кот, а не еда",
    "items": [],
}


def _completion_response(content: str, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
        },
    )


@pytest.fixture
def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient()


@pytest.fixture
def vlm_client(http_client: httpx.AsyncClient) -> VLMClient:
    return VLMClient(
        http_client=http_client,
        base_url=BASE_URL,
        api_key="test-key",
        model="test-model",
        max_retries=3,
    )


@respx.mock
async def test_analyze_text_success(
    vlm_client: VLMClient,
) -> None:
    route = respx.post(CHAT_URL).mock(
        return_value=_completion_response(json.dumps(VALID_ANALYSIS))
    )

    analysis = await vlm_client.analyze_text("гречка 200 г и курица 150 г")

    assert analysis.is_food is True
    assert analysis.dish_name == "Гречка с курицей"
    assert len(analysis.items) == 2
    assert analysis.items[0].weight_grams == 200.0

    assert route.called
    request = route.calls[0].request
    assert request.headers["Authorization"] == "Bearer test-key"
    body = json.loads(request.content)
    assert body["response_format"] == {"type": "json_object"}
    assert body["model"] == "test-model"
    system_prompt = body["messages"][0]["content"]
    assert "JSON" in system_prompt
    assert "is_food" in system_prompt


@respx.mock
async def test_analyze_photo_sends_image_payload(
    vlm_client: VLMClient,
) -> None:
    route = respx.post(CHAT_URL).mock(
        return_value=_completion_response(json.dumps(VALID_ANALYSIS))
    )

    analysis = await vlm_client.analyze_photo(
        "YWJj", hint="тарелка супа, 300 г", mime_type="image/jpeg"
    )

    assert analysis.is_food is True
    body = json.loads(route.calls[0].request.content)
    user_content = body["messages"][1]["content"]
    assert user_content[0]["type"] == "text"
    assert "тарелка супа" in user_content[0]["text"]
    assert user_content[1]["type"] == "image_url"
    assert user_content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


@respx.mock
async def test_markdown_fenced_json_is_cleaned(
    vlm_client: VLMClient,
) -> None:
    fenced = f"```json\n{json.dumps(VALID_ANALYSIS, ensure_ascii=False)}\n```"
    respx.post(CHAT_URL).mock(return_value=_completion_response(fenced))

    analysis = await vlm_client.analyze_text("борщ")
    assert analysis.dish_name == "Гречка с курицей"
    assert len(analysis.items) == 2


@respx.mock
async def test_json_without_fences_but_with_text_around(
    vlm_client: VLMClient,
) -> None:
    content = f"Here is the result: {json.dumps(VALID_ANALYSIS)} — done."
    respx.post(CHAT_URL).mock(return_value=_completion_response(content))

    analysis = await vlm_client.analyze_text("омлет")
    assert analysis.dish_name == "Гречка с курицей"


@respx.mock
async def test_is_food_false(
    vlm_client: VLMClient,
) -> None:
    respx.post(CHAT_URL).mock(
        return_value=_completion_response(json.dumps(NOT_FOOD_ANALYSIS))
    )

    analysis = await vlm_client.analyze_text("фото моего кота")
    assert analysis.is_food is False
    assert analysis.items == []
    assert analysis.notes == "На фото кот, а не еда"


@respx.mock
async def test_retries_on_500_and_then_succeeds(
    vlm_client: VLMClient,
) -> None:
    route = respx.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(500, json={"error": "server error"}),
            _completion_response(json.dumps(VALID_ANALYSIS)),
        ]
    )

    analysis = await vlm_client.analyze_text("паста")
    assert analysis.is_food is True
    assert route.call_count == 2


@respx.mock
async def test_retries_on_429_and_then_succeeds(
    vlm_client: VLMClient,
) -> None:
    route = respx.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            _completion_response(json.dumps(VALID_ANALYSIS)),
        ]
    )

    analysis = await vlm_client.analyze_text("суп")
    assert analysis.is_food is True
    assert route.call_count == 2


@respx.mock
async def test_exhausted_retries_raise_rate_limit_error(
    vlm_client: VLMClient,
) -> None:
    route = respx.post(CHAT_URL).mock(
        return_value=httpx.Response(429, headers={"Retry-After": "0"})
    )

    with pytest.raises(ExternalAPIError) as exc_info:
        await vlm_client.analyze_text("суп")
    assert route.call_count == 3
    assert isinstance(exc_info.value, RateLimitError)


@respx.mock
async def test_no_retry_on_400(
    vlm_client: VLMClient,
) -> None:
    route = respx.post(CHAT_URL).mock(
        return_value=httpx.Response(400, json={"error": "bad request"})
    )

    with pytest.raises(ExternalAPIError) as exc_info:
        await vlm_client.analyze_text("суп")
    assert route.call_count == 1
    assert exc_info.value.status_code == 400


@respx.mock
async def test_timeout_raises_external_api_error_and_retries(
    vlm_client: VLMClient,
) -> None:
    route = respx.post(CHAT_URL).mock(
        side_effect=httpx.ReadTimeout("read timeout")
    )

    with pytest.raises(ExternalAPIError):
        await vlm_client.analyze_text("салат")
    assert route.call_count == 3


@respx.mock
async def test_invalid_json_content_raises(
    vlm_client: VLMClient,
) -> None:
    respx.post(CHAT_URL).mock(
        return_value=_completion_response("I cannot analyze this meal")
    )

    with pytest.raises(InvalidModelResponseError):
        await vlm_client.analyze_text("салат")


@respx.mock
async def test_json_not_matching_schema_raises(
    vlm_client: VLMClient,
) -> None:
    invalid = {"is_food": True, "dish_name": "Суп", "items": [{"name": "Вода"}]}
    respx.post(CHAT_URL).mock(
        return_value=_completion_response(json.dumps(invalid))
    )

    with pytest.raises(InvalidModelResponseError):
        await vlm_client.analyze_text("суп")


@respx.mock
async def test_unexpected_response_structure_raises(
    vlm_client: VLMClient,
) -> None:
    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, json={"choices": []}))

    with pytest.raises(InvalidModelResponseError):
        await vlm_client.analyze_text("суп")
