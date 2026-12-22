"""Speech to text through ``/audio/transcriptions`` and the Realtime WebSocket."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx

from ..errors import ConfigurationError, InvalidInputError, MalformedProviderResponseError
from ..languages import LanguageTag, extend_language_registry, language_value
from ..providers import CapabilityDeclaration, CapabilityId
from ..providers.openai_compatible import (
    IDENTITY,
    PROVIDER_ID,
    OpenAICompatibleConfig,
    OpenAICompatibleTransport,
)
from .models import ProviderSTTResult, STTSegment, STTWord
from .openai_compatible_stream import OpenAICompatibleSTTStream, Socket, connect_realtime

_CONTENT_TYPES = {
    "mp3": "audio/mpeg",
    "mpeg": "audio/mpeg",
    "mpga": "audio/mpeg",
    "m4a": "audio/mp4",
}


def _words(items: object) -> tuple[STTWord, ...]:
    if not isinstance(items, list):
        return ()
    return tuple(
        STTWord(str(item["word"]), float(item["start"]), float(item["end"])) for item in items
    )


class OpenAICompatibleSTTProvider:
    identity = IDENTITY
    capabilities: tuple[CapabilityDeclaration, ...] = (
        CapabilityDeclaration(CapabilityId.SPEECH_TO_TEXT),
    )

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        *,
        client: httpx.AsyncClient | None = None,
        connector: Callable[[OpenAICompatibleConfig, str], Awaitable[Socket]] = connect_realtime,
    ) -> None:
        self.config = config
        self._transport = OpenAICompatibleTransport(config, client=client)
        self._connect = connector
        # Only a configured realtime model makes this a streaming provider.
        if config.stt_realtime_model:
            self.open_stream = self._open_stream

    @asynccontextmanager
    async def _open_stream(
        self,
        *,
        language: LanguageTag | None,
        sampling_rate: int,
        request_id: str,
        model_id: str | None = None,
    ) -> AsyncIterator[OpenAICompatibleSTTStream]:
        model = model_id or self.config.stt_realtime_model
        assert model is not None
        socket = await self._connect(self.config, request_id)
        try:
            stream = OpenAICompatibleSTTStream(
                socket,
                language=language,
                sampling_rate=sampling_rate,
                model_id=model,
                request_id=request_id,
            )
            await stream.start()
            yield stream
        finally:
            await socket.close()

    async def start(self) -> None:
        await self._transport.start()

    async def close(self) -> None:
        await self._transport.close()

    def model_id_for(self, language: LanguageTag | None) -> str:
        model = language_value(self.config.stt_model_ids, language) or self.config.stt_model_id
        if not model:
            raise ConfigurationError(
                "OpenAI-compatible STT model is not configured", provider=PROVIDER_ID
            )
        return model

    async def transcribe_batch(
        self,
        audio: tuple[bytes, ...],
        *,
        language: LanguageTag | None,
        audio_format: str,
        sampling_rate: int,
        request_id: str,
        with_timestamps: bool = False,
        word_timestamps: bool = False,
    ) -> tuple[ProviderSTTResult, ...]:
        if not audio or any(not isinstance(item, bytes) or not item for item in audio):
            raise InvalidInputError(
                "Audio cannot be empty", provider=PROVIDER_ID, request_id=request_id
            )
        model = self.model_id_for(language)
        timestamps = with_timestamps or word_timestamps
        form: dict[str, Any] = {
            "model": model,
            "response_format": "verbose_json" if timestamps else "json",
        }
        if language is not None:
            form["language"] = language.language
        if timestamps:
            form["timestamp_granularities[]"] = ["segment", *(["word"] if word_timestamps else [])]
        extension = audio_format.lower()
        content_type = _CONTENT_TYPES.get(extension, f"audio/{extension}")

        results = []
        for clip in audio:
            response = await self._transport.post(
                "/audio/transcriptions",
                capability=CapabilityId.SPEECH_TO_TEXT,
                request_id=request_id,
                data=form,
                files={"file": (f"audio.{extension}", clip, content_type)},
            )
            results.append(self._parse(response, model, language, request_id))
        return tuple(results)

    def _parse(
        self,
        response: httpx.Response,
        model: str,
        language: LanguageTag | None,
        request_id: str,
    ) -> ProviderSTTResult:
        try:
            data = response.json()
            if not isinstance(data, Mapping) or not isinstance(data.get("text"), str):
                raise TypeError("text is missing")
            words = _words(data.get("words"))
            segments = tuple(
                STTSegment(
                    str(item["text"]).strip(),
                    float(item["start"]),
                    float(item["end"]),
                    tuple(word for word in words if item["start"] <= word.start < item["end"]),
                )
                for item in data.get("segments") or ()
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise MalformedProviderResponseError(
                "Malformed transcription response",
                provider=PROVIDER_ID,
                capability=CapabilityId.SPEECH_TO_TEXT.value,
                request_id=request_id,
            ) from exc
        detected = language
        if detected is None and isinstance(data.get("language"), str):
            # Servers answer with a code ("hi") or a name ("hindi").
            reported = data["language"].strip().lower()
            detected = next(
                (
                    item.tag
                    for item in extend_language_registry(self.config.languages).definitions()
                    if reported in {item.tag.language, item.name.lower()}
                ),
                None,
            )
        return ProviderSTTResult(
            text=data["text"].strip(),
            model_id=model,
            request_id=response.headers.get("x-request-id"),
            detected_language=detected,
            segments=segments,
            words=words,
        )
