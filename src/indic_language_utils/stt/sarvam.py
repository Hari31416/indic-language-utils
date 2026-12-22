"""Sarvam multipart speech transcription adapter."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

import httpx

from ..concurrency import ConcurrencyLimiter
from ..errors import (
    InvalidInputError,
    MalformedProviderResponseError,
    ProviderTimeoutError,
    TransientProviderError,
    UnsupportedLanguageError,
)
from ..languages import DEFAULT_LANGUAGE_REGISTRY, LanguageTag, language_value
from ..models import ProviderIdentity
from ..providers import CapabilityDeclaration, CapabilityId
from ..providers.bhashini import JsonResponse, _header
from ..providers.sarvam import SarvamConfig, _raise_sarvam_status, sarvam_language_code
from ..retry import retry
from .models import ProviderSTTResult, STTSegment, STTWord
from .sarvam_stream import SarvamSTTStream, open_sarvam_stt_stream

logger = logging.getLogger(__name__)


class SarvamSTTProvider:
    identity = ProviderIdentity("sarvam", "Sarvam AI")
    capabilities: tuple[CapabilityDeclaration, ...]

    def __init__(self, config: SarvamConfig, *, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self._client = client
        self._owns_client = client is None
        self._limiter = ConcurrencyLimiter(config.max_concurrency)
        languages = (
            frozenset(item.tag for item in DEFAULT_LANGUAGE_REGISTRY.definitions())
            if config.stt_model_id
            else frozenset(DEFAULT_LANGUAGE_REGISTRY.resolve(key) for key in config.stt_model_ids)
        )
        self.capabilities = (
            CapabilityDeclaration(CapabilityId.SPEECH_TO_TEXT, languages=languages),
        )

    async def start(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient()

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    def model_id_for(self, language: LanguageTag | None) -> str:
        tag = str(DEFAULT_LANGUAGE_REGISTRY.resolve(language)) if language else None
        model_id = language_value(self.config.stt_model_ids, language) or self.config.stt_model_id
        if not model_id:
            raise UnsupportedLanguageError(
                "No Sarvam STT model is configured for this language",
                provider="sarvam",
                capability=CapabilityId.SPEECH_TO_TEXT.value,
                details={"language": tag or "unspecified"},
            )
        return model_id

    @asynccontextmanager
    async def open_stream(
        self,
        *,
        language: LanguageTag | None,
        sampling_rate: int,
        request_id: str,
        model_id: str | None = None,
    ) -> AsyncIterator[SarvamSTTStream]:
        configured = self.model_id_for(language)
        selected = model_id or (configured if configured == "saaras:v4" else "saaras:v3-realtime")
        async with self._limiter.slot("sarvam", CapabilityId.SPEECH_TO_TEXT):
            async with open_sarvam_stt_stream(
                self.config,
                language=language,
                sampling_rate=sampling_rate,
                model_id=selected,
                request_id=request_id,
            ) as stream:
                yield stream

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
                "Sarvam STT audio cannot be empty", provider="sarvam", request_id=request_id
            )
        model_id = self.model_id_for(language)
        client = self._client
        owns_call_client = client is None
        if client is None:
            client = httpx.AsyncClient()
        results: list[ProviderSTTResult] = []
        want_timestamps = with_timestamps or word_timestamps
        try:
            for clip in audio:
                form = {"model": model_id, "mode": "transcribe"}
                if language is not None:
                    form["language_code"] = sarvam_language_code(language)
                if want_timestamps:
                    form["with_timestamps"] = "true"

                async def send(form: dict[str, str] = form, clip: bytes = clip) -> JsonResponse:
                    async with self._limiter.slot("sarvam", CapabilityId.SPEECH_TO_TEXT):
                        try:
                            response = await client.post(
                                f"{self.config.endpoint.rstrip('/')}/speech-to-text",
                                headers={"api-subscription-key": self.config.api_key.reveal()},
                                data=form,
                                files={"file": (f"audio.{audio_format}", clip)},
                                timeout=self.config.timeout_seconds,
                            )
                        except httpx.TimeoutException as exc:
                            raise ProviderTimeoutError(
                                "Sarvam STT timed out", provider="sarvam"
                            ) from exc
                        except httpx.TransportError as exc:
                            raise TransientProviderError(
                                "Sarvam STT transport failed", provider="sarvam"
                            ) from exc
                    try:
                        data: object = response.json()
                    except ValueError:
                        data = None
                    wrapped = JsonResponse(response.status_code, data, response.headers)
                    _raise_sarvam_status("sarvam", CapabilityId.SPEECH_TO_TEXT, wrapped, request_id)
                    return wrapped

                response = await retry(send, self.config.retry_policy)
                data = response.data
                if not isinstance(data, Mapping) or not isinstance(data.get("transcript"), str):
                    raise MalformedProviderResponseError(
                        "Sarvam returned a malformed STT response",
                        provider="sarvam",
                        capability=CapabilityId.SPEECH_TO_TEXT.value,
                        request_id=request_id,
                    )
                response_id = data.get("request_id")
                raw_language = data.get("language_code")
                detected_language = (
                    DEFAULT_LANGUAGE_REGISTRY.resolve(raw_language)
                    if isinstance(raw_language, str) and raw_language != "unknown"
                    else None
                )
                segments: list[STTSegment] = []
                words: list[STTWord] = []

                raw_segments = data.get("segments")
                if isinstance(raw_segments, (list, tuple)):
                    for seg in raw_segments:
                        if isinstance(seg, Mapping):
                            s_text = str(seg.get("text", seg.get("transcript", "")))
                            try:
                                raw_s = seg.get("start_time_seconds", seg.get("start", 0.0))
                                raw_e = seg.get("end_time_seconds", seg.get("end", 0.0))
                                s_start = float(raw_s)
                                s_end = float(raw_e)
                            except (TypeError, ValueError):
                                continue
                            segments.append(STTSegment(text=s_text, start=s_start, end=s_end))

                raw_timestamps = data.get("timestamps")
                if isinstance(raw_timestamps, Mapping):
                    raw_words = raw_timestamps.get("words")
                    raw_starts = raw_timestamps.get("start_time_seconds")
                    raw_ends = raw_timestamps.get("end_time_seconds")
                    if (
                        isinstance(raw_words, (list, tuple))
                        and isinstance(raw_starts, (list, tuple))
                        and isinstance(raw_ends, (list, tuple))
                    ):
                        if len(raw_words) == len(raw_starts) == len(raw_ends):
                            for w_text, s_time, e_time in zip(
                                raw_words, raw_starts, raw_ends, strict=True
                            ):
                                try:
                                    s_float = float(s_time)
                                    e_float = float(e_time)
                                except (TypeError, ValueError):
                                    continue
                                word_item = STTWord(
                                    word=str(w_text),
                                    start=s_float,
                                    end=e_float,
                                )
                                words.append(word_item)
                        else:
                            logger.warning(
                                "Sarvam returned mismatched timestamp array lengths: "
                                "words=%d, start_time_seconds=%d, end_time_seconds=%d",
                                len(raw_words),
                                len(raw_starts),
                                len(raw_ends),
                            )

                if segments and words:
                    updated_segments: list[STTSegment] = []
                    for seg in segments:
                        seg_words = tuple(
                            w for w in words if seg.start <= w.start and w.end <= seg.end + 0.05
                        )
                        updated_segments.append(
                            STTSegment(
                                text=seg.text,
                                start=seg.start,
                                end=seg.end,
                                words=seg_words,
                            )
                        )
                    segments = updated_segments
                elif not segments and words:
                    segments = [
                        STTSegment(
                            text=w.word,
                            start=w.start,
                            end=w.end,
                            words=(w,),
                        )
                        for w in words
                    ]

                results.append(
                    ProviderSTTResult(
                        data["transcript"],
                        model_id,
                        response_id
                        if isinstance(response_id, str)
                        else _header(response.headers, "x-request-id"),
                        detected_language,
                        segments=tuple(segments),
                        words=tuple(words),
                    )
                )
            return tuple(results)
        finally:
            if owns_call_client:
                await client.aclose()
