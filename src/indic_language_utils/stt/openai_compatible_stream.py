"""Live transcription over the OpenAI Realtime WebSocket."""

from __future__ import annotations

import base64
import json
import sys
from array import array
from collections.abc import AsyncIterator, Mapping
from typing import Any, Protocol

from ..errors import (
    AuthenticationError,
    InvalidInputError,
    MalformedProviderResponseError,
    MissingOptionalDependencyError,
    TransientProviderError,
)
from ..languages import LanguageTag
from ..providers import CapabilityId
from ..providers.openai_compatible import PROVIDER_ID, OpenAICompatibleConfig
from .streaming import STTStreamEvent

REALTIME_SAMPLE_RATE = 24_000
_PREFIX = "conversation.item.input_audio_transcription."


class Socket(Protocol):
    async def send(self, message: str) -> None: ...

    async def close(self) -> None: ...

    def __aiter__(self) -> AsyncIterator[str | bytes]: ...


class Resampler:
    """Convert a stream of 16-bit little-endian mono PCM to another sample rate."""

    def __init__(self, source_rate: int, target_rate: int = REALTIME_SAMPLE_RATE) -> None:
        self._step = source_rate / target_rate
        self._position = 0.0
        self._samples = array("h")
        self._odd = b""

    def convert(self, pcm: bytes) -> bytes:
        if self._step == 1:
            return pcm
        data = self._odd + pcm
        usable = len(data) - len(data) % 2
        self._odd = data[usable:]
        chunk = array("h", data[:usable])
        if sys.byteorder == "big":
            chunk.byteswap()
        self._samples.extend(chunk)
        output = array("h")
        while self._position + 1 < len(self._samples):
            index = int(self._position)
            fraction = self._position - index
            left, right = self._samples[index], self._samples[index + 1]
            output.append(round(left + (right - left) * fraction))
            self._position += self._step
        used = min(int(self._position), len(self._samples))
        del self._samples[:used]
        self._position -= used
        if sys.byteorder == "big":
            output.byteswap()
        return output.tobytes()


async def connect_realtime(config: OpenAICompatibleConfig, request_id: str) -> Socket:
    try:
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus, WebSocketException
    except ImportError as exc:
        raise MissingOptionalDependencyError(
            "Install indic-language-utils[streaming] for live transcription",
            provider=PROVIDER_ID,
        ) from exc
    # http -> ws and https -> wss
    url = "ws" + config.endpoint.removeprefix("http") + "/realtime?intent=transcription"
    headers = {}
    if config.api_key is not None:
        headers["Authorization"] = f"Bearer {config.api_key.reveal()}"
    context: dict[str, Any] = {
        "provider": PROVIDER_ID,
        "capability": CapabilityId.SPEECH_TO_TEXT.value,
        "request_id": request_id,
    }
    try:
        return await connect(url, additional_headers=headers, open_timeout=config.timeout_seconds)
    except InvalidStatus as exc:
        if exc.response.status_code in {401, 403}:
            raise AuthenticationError("Realtime authentication failed", **context) from exc
        raise TransientProviderError(
            f"Realtime connection failed with HTTP {exc.response.status_code}", **context
        ) from exc
    except (OSError, TimeoutError, WebSocketException) as exc:
        raise TransientProviderError("Realtime connection failed", **context) from exc


class OpenAICompatibleSTTStream:
    """One manually committed turn: audio in, transcript deltas out."""

    def __init__(
        self,
        socket: Socket,
        *,
        language: LanguageTag | None,
        sampling_rate: int,
        model_id: str,
        request_id: str,
    ) -> None:
        self._socket = socket
        self._resampler = Resampler(sampling_rate)
        self.language = language
        self.model_id = model_id
        self.request_id = request_id
        self._sent_audio = False
        self._finished = False

    async def start(self) -> None:
        transcription: dict[str, object] = {"model": self.model_id}
        if self.language is not None:
            transcription["languages"] = [self.language.language]
        await self._send(
            {
                "type": "session.update",
                "session": {
                    "type": "transcription",
                    "audio": {
                        "input": {
                            "format": {"type": "audio/pcm", "rate": REALTIME_SAMPLE_RATE},
                            "transcription": transcription,
                            "turn_detection": None,
                        }
                    },
                },
            }
        )

    async def send_audio(self, pcm: bytes) -> None:
        if self._finished:
            raise InvalidInputError("STT stream has finished", provider=PROVIDER_ID)
        converted = self._resampler.convert(pcm)
        if converted:
            self._sent_audio = True
            await self._send(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(converted).decode("ascii"),
                }
            )

    async def finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        if self._sent_audio:
            await self._send({"type": "input_audio_buffer.commit"})
        else:
            await self._socket.close()

    async def events(self) -> AsyncIterator[STTStreamEvent]:
        partials: dict[str, str] = {}
        committed: str | None = None
        async for raw in self._socket:
            try:
                data = json.loads(raw)
                if not isinstance(data, Mapping):
                    raise ValueError
                kind = str(data.get("type", ""))
                item = str(data.get("item_id", ""))
                if kind == "input_audio_buffer.committed" and self._finished:
                    committed = item
                elif kind == _PREFIX + "delta":
                    partials[item] = partials.get(item, "") + str(data["delta"])
                    yield self._event("partial", partials[item])
                elif kind == _PREFIX + "completed":
                    partials.pop(item, None)
                    yield self._event("final", str(data["transcript"]).strip())
                    if self._finished and committed in (None, item):
                        return
                elif kind in {"error", _PREFIX + "failed"}:
                    error = data.get("error")
                    message = error.get("message") if isinstance(error, Mapping) else None
                    raise TransientProviderError(
                        str(message or "Realtime transcription failed"),
                        provider=PROVIDER_ID,
                        capability=CapabilityId.SPEECH_TO_TEXT.value,
                        request_id=self.request_id,
                    )
            except (ValueError, KeyError) as exc:
                raise MalformedProviderResponseError(
                    "Malformed realtime event",
                    provider=PROVIDER_ID,
                    capability=CapabilityId.SPEECH_TO_TEXT.value,
                    request_id=self.request_id,
                ) from exc
        if self._sent_audio:
            raise TransientProviderError(
                "Realtime connection closed before the transcript was complete",
                provider=PROVIDER_ID,
                capability=CapabilityId.SPEECH_TO_TEXT.value,
                request_id=self.request_id,
            )

    async def _send(self, message: dict[str, object]) -> None:
        await self._socket.send(json.dumps(message))

    def _event(self, kind: Any, text: str) -> STTStreamEvent:
        return STTStreamEvent(
            kind, text, self.language, PROVIDER_ID, self.model_id, self.request_id
        )
