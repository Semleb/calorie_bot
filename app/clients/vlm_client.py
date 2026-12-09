import json
import re
from typing import Any

import httpx
from pydantic import ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.clients.exceptions import (
    ExternalAPIError,
    InvalidModelResponseError,
    RateLimitError,
    is_retryable_exception,
)
from app.domain.models import DishAnalysis

SYSTEM_PROMPT = """You are a professional nutrition analysis assistant.
Analyze a meal from a photo or a text description and respond with ONLY a single valid JSON object.
Do not wrap the JSON in markdown code fences. Do not add comments or explanations outside the JSON.

The JSON must strictly match this schema:
{
  "is_food": true,
  "dish_name": "string, dish name in Russian",
  "confidence": 0.85,
  "notes": "string or null, short warning about hidden fats, oil or uncertainty",
  "items": [
    {
      "name": "string, ingredient name in Russian",
      "weight_grams": 150.0,
      "kcal_per_100g": 120.0,
      "protein_per_100g": 5.0,
      "fat_per_100g": 3.0,
      "carbs_per_100g": 18.0
    }
  ]
}

Rules:
1. If there is no food on the photo or in the text, set "is_food" to false, "items" to [] and give a short reason in "notes".
2. Estimate realistic portion weights in grams. Never return weight_grams greater than 5000.
3. kcal_per_100g must be realistic and never greater than 950.
4. Provide per-100-gram values for protein, fat and carbohydrates in grams.
5. "confidence" is a number from 0.0 to 1.0.
6. Use Russian for "dish_name", ingredient names and "notes".
7. Split the meal into individual ingredients when possible.
8. Respond with JSON only."""

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class VLMClient:
    def __init__(
        self,
        http_client: httpx.AsyncClient,
        base_url: str,
        api_key: str,
        model: str,
        max_retries: int = 3,
    ) -> None:
        self._http = http_client
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._max_retries = max(max_retries, 1)

    async def analyze_photo(
        self,
        image_base64: str,
        hint: str | None = None,
        mime_type: str = "image/jpeg",
    ) -> DishAnalysis:
        text_prompt = "Analyze the meal on this photo. Identify dishes and ingredients."
        if hint:
            text_prompt += f" User hint: {hint.strip()}"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": text_prompt},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{mime_type};base64,{image_base64}",
                        },
                    },
                ],
            },
        ]
        return await self._chat_completion(messages)

    async def analyze_text(self, text: str) -> DishAnalysis:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Analyze this meal description: {text.strip()}",
            },
        ]
        return await self._chat_completion(messages)

    async def _chat_completion(self, messages: list[dict[str, Any]]) -> DishAnalysis:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": 0.1,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self._base_url}/chat/completions"

        body: DishAnalysis | None = None
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._max_retries),
                wait=wait_exponential_jitter(multiplier=0.5, max=8.0, jitter=0.3),
                retry=retry_if_exception(is_retryable_exception),
                reraise=True,
            ):
                with attempt:
                    response = await self._http.post(url, json=payload, headers=headers)
                    self._raise_for_status(response)
                    body = self._parse_response_body(response)
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            raise ExternalAPIError(
                "VLM API is temporarily unavailable (network error)"
            ) from exc

        if body is None:
            raise ExternalAPIError("VLM API returned an empty response")
        return body

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        if response.status_code == 429:
            retry_after_raw = response.headers.get("Retry-After")
            retry_after = float(retry_after_raw) if retry_after_raw else None
            raise RateLimitError(
                "VLM API rate limit exceeded", retry_after=retry_after
            )
        raise ExternalAPIError(
            f"VLM API responded with HTTP {response.status_code}",
            status_code=response.status_code,
        )

    @classmethod
    def _parse_response_body(cls, response: httpx.Response) -> DishAnalysis:
        try:
            data = response.json()
        except ValueError as exc:
            raise InvalidModelResponseError("VLM response is not valid JSON") from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise InvalidModelResponseError(
                "VLM response has an unexpected structure"
            ) from exc

        if not isinstance(content, str) or not content.strip():
            raise InvalidModelResponseError("VLM response content is empty")

        raw_json = cls._extract_json_object(content)
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise InvalidModelResponseError(
                "Could not extract a JSON object from the model response"
            ) from exc

        try:
            return DishAnalysis.model_validate(parsed)
        except ValidationError as exc:
            raise InvalidModelResponseError(
                f"VLM response does not match the expected schema: {exc}"
            ) from exc

    @staticmethod
    def _extract_json_object(content: str) -> str:
        text = content.strip()
        fence_match = _JSON_FENCE_RE.search(text)
        if fence_match:
            text = fence_match.group(1).strip()

        start = text.find("{")
        if start == -1:
            raise InvalidModelResponseError(
                "No JSON object found in the model response"
            )

        decoder = json.JSONDecoder()
        try:
            parsed, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise InvalidModelResponseError(
                "Malformed JSON object in the model response"
            ) from exc
        return json.dumps(parsed, ensure_ascii=False)
