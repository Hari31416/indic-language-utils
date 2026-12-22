"""Batch and streamed text to speech through ``/audio/speech``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

import httpx

from ..errors import InvalidInputError, MalformedProviderResponseError
from ..languages import LanguageTag
from ..providers import CapabilityDeclaration, CapabilityId
from ..providers.openai_compatible import (
    IDENTITY,
    PROVIDER_ID,
    OpenAICompatibleConfig,
    OpenAICompatibleTransport,
    language_value,
)
from .models import ProviderTTSResult, TTSOptions
from .openai_compatible_audio import join_audio, require_joinable, split_text
from .streaming import TTSStreamEvent


class OpenAICompatibleTTSProvider:
    identity = IDENTITY
    capabilities: tuple[CapabilityDeclaration, ...] = (
        CapabilityDeclaration(CapabilityId.TEXT_TO_SPEECH),
    )

    def __init__(
        self, config: OpenAICompatibleConfig, *, client: httpx.AsyncClient | None = None
    ) -> None:
        self.config = config
        self._transport = OpenAICompatibleTransport(config, client=client)

    async def start(self) -> None:
        await self._transport.start()

    async def close(self) -> None:
        await self._transport.close()

    def model_id_for(self, language: LanguageTag | None) -> str | None:
        return language_value(self.config.tts_model_ids, language) or self.config.tts_model_id

    async def synthesize_batch(
        self,
        texts: tuple[str, ...],
        *,
        language: LanguageTag | None,
        options: TTSOptions,
        request_id: str,
    ) -> tuple[ProviderTTSResult, ...]:
        body = self._body(language, options, request_id)
        audio_format = str(body["response_format"])
        model = body.get("model")
        results = []
        for text in texts:
            parts = split_text(text, self.config.tts_max_input_chars)
            if len(parts) > 1:
                require_joinable(audio_format, request_id)
            clips = []
            for part in parts:
                response = await self._transport.post(
                    "/audio/speech",
                    capability=CapabilityId.TEXT_TO_SPEECH,
                    request_id=request_id,
                    json={**body, "input": part},
                )
                content_type = response.headers.get("content-type", "")
                if not response.content or "json" in content_type:
                    raise self._no_audio(request_id)
                clips.append(response.content)
            results.append(
                ProviderTTSResult(
                    join_audio(clips, audio_format, request_id),
                    audio_format,
                    str(model) if model else None,
                    response.headers.get("x-request-id"),
                )
            )
        return tuple(results)

    @asynccontextmanager
    async def open_stream(
        self,
        *,
        language: LanguageTag,
        options: TTSOptions,
        request_id: str,
        model_id: str | None = None,
    ) -> AsyncIterator[OpenAICompatibleTTSStream]:
        parameters = dict(options.parameters)
        parameters["response_format"] = "pcm"
        if model_id:
            parameters["model"] = model_id
        body = self._body(language, TTSOptions(parameters), request_id)
        yield OpenAICompatibleTTSStream(self, body, language, request_id)

    def _body(
        self, language: LanguageTag | None, options: TTSOptions, request_id: str
    ) -> dict[str, object]:
        parameters = dict(options.parameters)
        if "input" in parameters:
            raise InvalidInputError(
                "TTS options cannot override input", provider=PROVIDER_ID, request_id=request_id
            )
        model = parameters.pop("model", None) or self.model_id_for(language)
        voice = (
            parameters.pop("voice", None)
            or language_value(self.config.tts_voices, language)
            or self.config.tts_voice
        )
        parameters.setdefault("response_format", self.config.tts_response_format)
        if model:
            parameters["model"] = model
        if voice:
            parameters["voice"] = voice
        return parameters

    @staticmethod
    def _no_audio(request_id: str) -> MalformedProviderResponseError:
        return MalformedProviderResponseError(
            "Speech response did not contain audio",
            provider=PROVIDER_ID,
            capability=CapabilityId.TEXT_TO_SPEECH.value,
            request_id=request_id,
        )


class OpenAICompatibleTTSStream:
    """Collect text, then emit 24 kHz PCM as the server sends it."""

    def __init__(
        self,
        provider: OpenAICompatibleTTSProvider,
        body: dict[str, object],
        language: LanguageTag,
        request_id: str,
    ) -> None:
        self._provider = provider
        self._body = body
        self.language = language
        self.request_id = request_id
        self._texts: list[str] = []
        self._events: asyncio.Queue[TTSStreamEvent | None] = asyncio.Queue()
        self._flushed = False

    async def send_text(self, text: str) -> None:
        if self._flushed or not isinstance(text, str) or not text.strip():
            raise InvalidInputError(
                "TTS stream expects non-empty text before flush", provider=PROVIDER_ID
            )
        self._texts.append(text)

    async def flush(self) -> None:
        if self._flushed:
            return
        if not self._texts:
            raise InvalidInputError("Cannot flush an empty TTS stream", provider=PROVIDER_ID)
        self._flushed = True
        try:
            limit = self._provider.config.tts_max_input_chars
            for part in split_text(" ".join(self._texts), limit):
                await self._speak(part)
            self._events.put_nowait(self._event("done", None))
        finally:
            self._events.put_nowait(None)

    async def events(self) -> AsyncIterator[TTSStreamEvent]:
        while (event := await self._events.get()) is not None:
            yield event

    async def _speak(self, text: str) -> None:
        async with self._provider._transport.stream(
            "/audio/speech",
            capability=CapabilityId.TEXT_TO_SPEECH,
            request_id=self.request_id,
            json={**self._body, "input": text},
        ) as response:
            if "json" in response.headers.get("content-type", ""):
                raise self._provider._no_audio(self.request_id)
            pending = b""
            received = False
            async for chunk in response.aiter_bytes():
                # Keep 16-bit samples whole across network chunks.
                pending += chunk
                usable = len(pending) - len(pending) % 2
                if usable:
                    self._events.put_nowait(self._event("audio", pending[:usable]))
                    pending = pending[usable:]
                    received = True
            if not received:
                raise self._provider._no_audio(self.request_id)

    def _event(self, kind: Literal["audio", "done"], audio: bytes | None) -> TTSStreamEvent:
        return TTSStreamEvent(
            kind,
            audio,
            "pcm",
            self.language,
            PROVIDER_ID,
            str(self._body.get("model", "")),
            self.request_id,
        )
