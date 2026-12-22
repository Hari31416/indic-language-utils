"""Configuration and HTTP transport for OpenAI-compatible endpoints."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

import httpx

from ..config import Secret, Settings
from ..errors import (
    AuthenticationError,
    ConfigurationError,
    InvalidInputError,
    PermissionDeniedError,
    ProviderTimeoutError,
    RateLimitError,
    TransientProviderError,
)
from ..languages import LanguageTag
from ..models import ProviderIdentity
from ..retry import RetryPolicy, retry
from .base import CapabilityId

PROVIDER_ID = "openai_compatible"
IDENTITY = ProviderIdentity(PROVIDER_ID, "OpenAI-compatible")
TRANSLATION_APIS = ("chat", "translate")
_ENV_PREFIX = "OPENAI_COMPATIBLE_"


def language_value(values: Mapping[str, str], language: LanguageTag | None) -> str | None:
    """Look up a per-language setting by full tag, then by language code."""
    if language is None:
        return None
    return values.get(str(language)) or values.get(language.language)


@dataclass(frozen=True, slots=True)
class OpenAICompatibleConfig:
    """Settings shared by the translation, STT, and TTS adapters.

    ``endpoint`` is the API base URL including the version, such as
    ``http://localhost:9000/v1``. The API key is optional for local servers.
    """

    endpoint: str
    api_key: Secret | None = None
    timeout_seconds: float = 60.0
    max_concurrency: int = 8
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    model: str | None = None
    translation_api: str = "chat"
    max_tokens: int | None = None
    temperature: float | None = None
    stt_model_id: str | None = None
    stt_model_ids: Mapping[str, str] = field(default_factory=dict)
    tts_model_id: str | None = None
    tts_model_ids: Mapping[str, str] = field(default_factory=dict)
    tts_voice: str | None = None
    tts_voices: Mapping[str, str] = field(default_factory=dict)
    tts_response_format: str = "wav"
    tts_max_input_chars: int = 4096
    stt_realtime_model: str | None = None

    def __post_init__(self) -> None:
        if not self.endpoint.startswith(("https://", "http://")):
            raise ConfigurationError("OpenAI-compatible endpoint must be an HTTP or HTTPS URL")
        if self.timeout_seconds <= 0 or self.max_concurrency < 1:
            raise ConfigurationError("OpenAI-compatible timeout and concurrency must be positive")
        if self.translation_api not in TRANSLATION_APIS:
            raise ConfigurationError("OpenAI-compatible translation_api must be chat or translate")
        if self.max_tokens is not None and self.max_tokens < 1:
            raise ConfigurationError("OpenAI-compatible max_tokens must be positive")
        if self.tts_max_input_chars < 1:
            raise ConfigurationError("OpenAI-compatible tts_max_input_chars must be positive")
        for name in ("stt_model_ids", "tts_model_ids", "tts_voices"):
            values = getattr(self, name)
            if not all(isinstance(item, str) and item for item in values.values()):
                raise ConfigurationError(f"OpenAI-compatible {name} values must be strings")
            object.__setattr__(self, name, MappingProxyType(dict(values)))

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        env: Mapping[str, str] | None = None,
        *,
        provider_name: str = PROVIDER_ID,
    ) -> OpenAICompatibleConfig:
        values = os.environ if env is None else env
        provider = settings.providers.get(provider_name)
        options: Mapping[str, Any] = provider.options if provider else {}

        def pick(name: str, fallback: object = None) -> Any:
            return values.get(_ENV_PREFIX + name) or fallback

        endpoint = pick("ENDPOINT_URL", provider.endpoint if provider else None)
        if not endpoint:
            raise ConfigurationError("OpenAI-compatible endpoint is not configured")
        api_key = pick("API_KEY")
        voices = options.get("tts_voices", {})
        if not isinstance(voices, Mapping):
            raise ConfigurationError("OpenAI-compatible tts_voices must be a table")
        try:
            max_tokens = pick("MAX_TOKENS", options.get("max_tokens"))
            temperature = options.get("temperature")
            return cls(
                endpoint=str(endpoint).rstrip("/"),
                api_key=Secret(api_key) if api_key else None,
                timeout_seconds=float(
                    pick("TIMEOUT_SECONDS", provider.timeout_seconds if provider else 60.0)
                ),
                max_concurrency=int(
                    pick("MAX_CONCURRENCY", provider.max_concurrency if provider else 8)
                ),
                retry_policy=RetryPolicy(
                    settings.retry.max_attempts,
                    settings.retry.base_delay_seconds,
                    settings.retry.max_delay_seconds,
                ),
                model=pick("MODEL", provider.model if provider else None),
                translation_api=str(
                    pick("TRANSLATION_API", options.get("translation_api", "chat"))
                ),
                max_tokens=int(max_tokens) if max_tokens is not None else None,
                temperature=float(temperature) if temperature is not None else None,
                stt_model_id=pick("STT_MODEL", provider.stt_model_id if provider else None),
                stt_model_ids=provider.stt_model_ids if provider else {},
                tts_model_id=pick("TTS_MODEL", provider.tts_model_id if provider else None),
                tts_model_ids=provider.tts_model_ids if provider else {},
                tts_voice=pick("TTS_VOICE", options.get("tts_voice")),
                tts_voices=voices,
                tts_response_format=str(options.get("tts_response_format", "wav")),
                tts_max_input_chars=int(options.get("tts_max_input_chars", 4096)),
                stt_realtime_model=pick("STT_REALTIME_MODEL", options.get("stt_realtime_model")),
            )
        except (TypeError, ValueError) as exc:
            raise ConfigurationError("OpenAI-compatible configuration is invalid") from exc


class OpenAICompatibleTransport:
    """Send authenticated POST requests with retries and stable errors."""

    def __init__(
        self, config: OpenAICompatibleConfig, *, client: httpx.AsyncClient | None = None
    ) -> None:
        # Imported here because concurrency imports this package.
        from ..concurrency import ConcurrencyLimiter

        self.config = config
        self._client = client
        self._owns_client = client is None
        self._limiter = ConcurrencyLimiter(config.max_concurrency)

    async def start(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient()

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    @asynccontextmanager
    async def stream(
        self, path: str, *, capability: CapabilityId, request_id: str, **kwargs: Any
    ) -> AsyncIterator[httpx.Response]:
        """Open a response to read as it arrives. Streams are not retried."""
        context = self._context(capability, request_id)
        client = self._client or httpx.AsyncClient()
        try:
            async with self._limiter.slot(PROVIDER_ID, capability):
                async with client.stream(
                    "POST",
                    self.config.endpoint + path,
                    headers=self._headers(),
                    timeout=self.config.timeout_seconds,
                    **kwargs,
                ) as response:
                    if not 200 <= response.status_code < 300:
                        await response.aread()
                    _raise_for_status(response, context)
                    yield response
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("OpenAI-compatible request timed out", **context) from exc
        except httpx.TransportError as exc:
            raise TransientProviderError("OpenAI-compatible transport failed", **context) from exc
        finally:
            if client is not self._client:
                await client.aclose()

    def _headers(self) -> dict[str, str]:
        if self.config.api_key is None:
            return {}
        return {"Authorization": f"Bearer {self.config.api_key.reveal()}"}

    @staticmethod
    def _context(capability: CapabilityId, request_id: str) -> dict[str, Any]:
        return {"provider": PROVIDER_ID, "capability": capability.value, "request_id": request_id}

    async def post(
        self, path: str, *, capability: CapabilityId, request_id: str, **kwargs: Any
    ) -> httpx.Response:
        headers = self._headers()
        context = self._context(capability, request_id)

        async def send(client: httpx.AsyncClient) -> httpx.Response:
            try:
                async with self._limiter.slot(PROVIDER_ID, capability):
                    response = await client.post(
                        self.config.endpoint + path,
                        headers=headers,
                        timeout=self.config.timeout_seconds,
                        **kwargs,
                    )
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(
                    "OpenAI-compatible request timed out", **context
                ) from exc
            except httpx.TransportError as exc:
                raise TransientProviderError(
                    "OpenAI-compatible transport failed", **context
                ) from exc
            _raise_for_status(response, context)
            return response

        if self._client is not None:
            client = self._client
            return await retry(lambda: send(client), self.config.retry_policy)
        async with httpx.AsyncClient() as client:
            return await retry(lambda: send(client), self.config.retry_policy)


def _raise_for_status(response: httpx.Response, context: dict[str, Any]) -> None:
    status = response.status_code
    if 200 <= status < 300:
        return
    detail = ""
    try:
        error = response.json().get("error")
        message = error.get("message") if isinstance(error, Mapping) else error
        if isinstance(message, str):
            detail = f": {message[:300]}"
    except (ValueError, AttributeError):
        pass
    message = f"OpenAI-compatible request failed with HTTP {status}{detail}"
    if status == 401:
        raise AuthenticationError(message, **context)
    if status == 403:
        raise PermissionDeniedError(message, **context)
    if status == 429:
        try:
            retry_after = float(response.headers["retry-after"])
        except (KeyError, ValueError):
            retry_after = None
        raise RateLimitError(message, retry_after=retry_after, **context)
    if status in {408, 504}:
        raise ProviderTimeoutError(message, **context)
    if status >= 500:
        raise TransientProviderError(message, **context)
    raise InvalidInputError(message, **context)
