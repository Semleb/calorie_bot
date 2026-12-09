import httpx

RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class ExternalAPIError(Exception):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code

    def __str__(self) -> str:
        if self.status_code is not None:
            return f"{self.message} (status={self.status_code})"
        return self.message


class RateLimitError(ExternalAPIError):
    def __init__(
        self,
        message: str = "External API rate limit exceeded",
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, status_code=429)
        self.retry_after = retry_after


class InvalidModelResponseError(ExternalAPIError):
    pass


class ProductNotFoundError(ExternalAPIError):
    def __init__(self, message: str = "Product not found") -> None:
        super().__init__(message, status_code=404)


def is_retryable_exception(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
        return True
    if isinstance(exc, ExternalAPIError):
        return exc.status_code in RETRYABLE_STATUS_CODES
    return False
