from __future__ import annotations

import io
import json
import wave
from array import array
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from indic_language_utils.config import ProviderSettings, Secret, Settings
from indic_language_utils.errors import (
    AuthenticationError,
    InvalidInputError,
    MalformedProviderResponseError,
)
from indic_language_utils.languages import DEFAULT_LANGUAGE_REGISTRY, LanguageTag
from indic_language_utils.providers import CapabilityId
from indic_language_utils.providers.factories import default_provider_factories
from indic_language_utils.providers.openai_compatible import OpenAICompatibleConfig
from indic_language_utils.retry import RetryPolicy
from indic_language_utils.server import routes
from indic_language_utils.server.app import create_app
from indic_language_utils.stt.openai_compatible import OpenAICompatibleSTTProvider
from indic_language_utils.stt.openai_compatible_stream import Resampler
from indic_language_utils.stt.protocols import StreamingSTTProvider
from indic_language_utils.translation import TranslationOptions
from indic_language_utils.translation.openai_compatible import (
    OpenAICompatibleTranslationProvider,
    language_name,
)
from indic_language_utils.tts.models import TTSOptions
from indic_language_utils.tts.openai_compatible import OpenAICompatibleTTSProvider
from indic_language_utils.tts.openai_compatible_audio import split_text

HINDI = DEFAULT_LANGUAGE_REGISTRY.normalize("hi")
ENGLISH = DEFAULT_LANGUAGE_REGISTRY.normalize("en")


def _config(**values: object) -> OpenAICompatibleConfig:
    return OpenAICompatibleConfig(
        "http://server/v1",
        retry_policy=RetryPolicy(max_attempts=1),
        **values,  # type: ignore[arg-type]
    )


def _client(respond: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(respond))


@pytest.mark.asyncio
async def test_tts_picks_voice_by_language_and_sends_bearer_key() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"RIFFaudio")

    config = _config(api_key=Secret("key"), tts_model_id="speak", tts_voices={"hi": "Kavya"})
    async with _client(respond) as client:
        provider = OpenAICompatibleTTSProvider(config, client=client)
        (result,) = await provider.synthesize_batch(
            ("नमस्ते",), language=HINDI, options=TTSOptions(), request_id="r"
        )

    assert str(seen[0].url) == "http://server/v1/audio/speech"
    assert seen[0].headers["Authorization"] == "Bearer key"
    assert json.loads(seen[0].content) == {
        "input": "नमस्ते",
        "model": "speak",
        "voice": "Kavya",
        "response_format": "wav",
    }
    assert (result.audio, result.audio_format) == (b"RIFFaudio", "wav")


@pytest.mark.asyncio
async def test_stt_sends_multipart_and_omits_auth_without_key() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": " नमस्ते "})

    async with _client(respond) as client:
        provider = OpenAICompatibleSTTProvider(_config(stt_model_id="core"), client=client)
        (result,) = await provider.transcribe_batch(
            (b"wave",), language=HINDI, audio_format="wav", sampling_rate=16000, request_id="r"
        )

    body = seen[0].content
    assert str(seen[0].url) == "http://server/v1/audio/transcriptions"
    assert "Authorization" not in seen[0].headers
    assert b'name="model"\r\n\r\ncore' in body
    assert b'name="language"\r\n\r\nhi' in body
    assert b'name="response_format"\r\n\r\njson' in body
    assert b'filename="audio.wav"' in body
    assert result.text == "नमस्ते"


@pytest.mark.asyncio
async def test_stt_reads_timestamps_and_detected_language() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert b"verbose_json" in request.content
        return httpx.Response(
            200,
            json={
                "text": "hello",
                "language": "english",
                "segments": [{"text": "hello", "start": 0, "end": 1}],
                "words": [{"word": "hello", "start": 0, "end": 0.5}],
            },
        )

    async with _client(respond) as client:
        provider = OpenAICompatibleSTTProvider(_config(stt_model_id="whisper"), client=client)
        (result,) = await provider.transcribe_batch(
            (b"wave",),
            language=None,
            audio_format="wav",
            sampling_rate=16000,
            request_id="r",
            word_timestamps=True,
        )

    assert result.detected_language == ENGLISH
    assert result.segments[0].words[0].word == "hello"


@pytest.mark.asyncio
async def test_chat_translation() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert str(request.url) == "http://server/v1/chat/completions"
        assert body["model"] == "llm"
        assert "from English to Hindi" in body["messages"][0]["content"]
        assert body["messages"][1] == {"role": "user", "content": "hello"}
        assert "max_tokens" not in body and "temperature" not in body
        return httpx.Response(200, json={"choices": [{"message": {"content": "नमस्ते\n"}}]})

    async with _client(respond) as client:
        provider = OpenAICompatibleTranslationProvider(_config(model="llm"), client=client)
        result = await provider.translate_batch(
            ("hello",), source=ENGLISH, target=HINDI, options=TranslationOptions(), request_id="r"
        )

    assert result.translations == ("नमस्ते",)


@pytest.mark.asyncio
async def test_translate_endpoint_sends_language_name() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://server/v1/translate"
        assert json.loads(request.content) == {
            "text": "hello",
            "target_language": "Hindi (Roman)",
            "max_tokens": 2048,
        }
        return httpx.Response(200, json={"text": "namaste"})

    async with _client(respond) as client:
        provider = OpenAICompatibleTranslationProvider(
            _config(translation_api="translate"), client=client
        )
        result = await provider.translate_batch(
            ("hello",),
            source=ENGLISH,
            target=LanguageTag("hi", "Latn", "IN"),
            options=TranslationOptions(),
            request_id="r",
        )

    assert result.translations == ("namaste",)


@pytest.mark.parametrize(
    ("api", "body"),
    [
        ("chat", {"choices": [{"finish_reason": "length", "message": {"content": "cut"}}]}),
        ("translate", {"text": "cut", "usage": {"completion_tokens": 2048}}),
    ],
)
@pytest.mark.asyncio
async def test_truncated_translation_is_an_error(api: str, body: dict[str, object]) -> None:
    async with _client(lambda _: httpx.Response(200, json=body)) as client:
        provider = OpenAICompatibleTranslationProvider(
            _config(translation_api=api, model="llm"), client=client
        )
        with pytest.raises(MalformedProviderResponseError, match="cut off"):
            await provider.translate_batch(
                ("hello",),
                source=ENGLISH,
                target=HINDI,
                options=TranslationOptions(),
                request_id="r",
            )


@pytest.mark.parametrize(
    ("status", "error"), [(400, InvalidInputError), (401, AuthenticationError)]
)
@pytest.mark.asyncio
async def test_http_errors_keep_server_message(status: int, error: type[Exception]) -> None:
    response = httpx.Response(status, json={"error": {"message": "unknown voice"}})
    async with _client(lambda _: response) as client:
        provider = OpenAICompatibleTTSProvider(_config(tts_model_id="speak"), client=client)
        with pytest.raises(error, match="unknown voice"):
            await provider.synthesize_batch(
                ("x",), language=HINDI, options=TTSOptions(), request_id="r"
            )


def test_script_qualified_language_names() -> None:
    assert language_name(LanguageTag("ks", "Arab", "IN")) == "Kashmiri (Perso-Arabic script)"
    assert language_name(ENGLISH) == "English"


@pytest.mark.parametrize(
    ("env", "registered"),
    [
        ({}, set()),
        ({"OPENAI_COMPATIBLE_ENDPOINT_URL": "http://s/v1"}, set()),
        (
            {
                "OPENAI_COMPATIBLE_ENDPOINT_URL": "http://s/v1",
                "OPENAI_COMPATIBLE_STT_MODEL": "core",
                "OPENAI_COMPATIBLE_TRANSLATION_API": "translate",
            },
            {CapabilityId.SPEECH_TO_TEXT, CapabilityId.TRANSLATION},
        ),
    ],
)
def test_adapters_need_an_endpoint_and_a_model(
    env: dict[str, str], registered: set[CapabilityId]
) -> None:
    factories = default_provider_factories()
    found = set()
    for capability in (
        CapabilityId.TRANSLATION,
        CapabilityId.SPEECH_TO_TEXT,
        CapabilityId.TEXT_TO_SPEECH,
    ):
        factory = factories.get(capability, "openai_compatible")
        assert factory is not None
        if factory.build(Settings(), env) is not None:
            found.add(capability)
    assert found == registered


def test_openai_api_key_is_never_picked_up() -> None:
    settings = Settings(providers={"openai_compatible": ProviderSettings(endpoint="http://s/v1")})
    config = OpenAICompatibleConfig.from_settings(settings, env={"OPENAI_API_KEY": "secret"})
    assert config.api_key is None


def test_client_endpoint_header_drops_the_server_key() -> None:
    app = create_app()
    seen: dict[str, str] = {}

    @app.get("/probe")
    def probe(request: Request) -> None:
        seen.update(
            routes._apply_request_overrides({"OPENAI_COMPATIBLE_API_KEY": "server"}, request)
        )

    # The static file mount is registered first, so move the probe ahead of it.
    app.router.routes.insert(0, app.router.routes.pop())
    TestClient(app).get("/probe", headers={"X-OpenAI-Compatible-Endpoint": "http://other/v1"})

    assert seen == {"OPENAI_COMPATIBLE_ENDPOINT_URL": "http://other/v1"}


def _wav(frames: bytes) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(24000)
        file.writeframes(frames)
    return output.getvalue()


def test_split_text_prefers_sentence_ends() -> None:
    assert split_text("one two. three। four five six", 10) == (
        "one two.",
        "three।",
        "four five",
        "six",
    )
    assert split_text("abcdefgh", 3) == ("abc", "def", "gh")


@pytest.mark.asyncio
async def test_long_text_is_split_and_wav_clips_are_joined() -> None:
    inputs: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        inputs.append(json.loads(request.content)["input"])
        return httpx.Response(200, content=_wav(b"\x01\x00" * len(inputs)))

    config = _config(tts_model_id="speak", tts_max_input_chars=6)
    async with _client(respond) as client:
        provider = OpenAICompatibleTTSProvider(config, client=client)
        (result,) = await provider.synthesize_batch(
            ("One. Two.",), language=HINDI, options=TTSOptions(), request_id="r"
        )
        with pytest.raises(InvalidInputError, match="cannot be joined"):
            await provider.synthesize_batch(
                ("One. Two.",),
                language=HINDI,
                options=TTSOptions({"response_format": "flac"}),
                request_id="r",
            )

    assert inputs == ["One.", "Two."]
    with wave.open(io.BytesIO(result.audio)) as joined:
        assert joined.getnframes() == 3


@pytest.mark.asyncio
async def test_tts_stream_emits_whole_samples() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for chunk in (b"abc", b"def"):
            yield chunk

    def respond(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["response_format"] == "pcm"
        return httpx.Response(200, content=chunks())

    async with _client(respond) as client:
        provider = OpenAICompatibleTTSProvider(_config(tts_model_id="speak"), client=client)
        async with provider.open_stream(
            language=HINDI, options=TTSOptions(), request_id="r"
        ) as stream:
            await stream.send_text("hello")
            await stream.flush()
            events = [event async for event in stream.events()]

    assert [event.kind for event in events] == ["audio", "audio", "done"]
    assert [event.audio for event in events[:2]] == [b"ab", b"cdef"]


class _FakeSocket:
    def __init__(self, replies: list[dict[str, object]]) -> None:
        self.replies = replies
        self.sent: list[dict[str, object]] = []
        self.closed = False

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def close(self) -> None:
        self.closed = True

    async def __aiter__(self) -> AsyncIterator[str]:
        for reply in self.replies:
            yield json.dumps(reply)


@pytest.mark.asyncio
async def test_realtime_stream_commits_and_accumulates_deltas() -> None:
    prefix = "conversation.item.input_audio_transcription."
    socket = _FakeSocket(
        [
            {"type": "input_audio_buffer.committed", "item_id": "a"},
            {"type": prefix + "delta", "item_id": "a", "delta": "नम"},
            {"type": prefix + "delta", "item_id": "a", "delta": "स्ते"},
            {"type": prefix + "completed", "item_id": "a", "transcript": "नमस्ते"},
        ]
    )

    async def connector(config: OpenAICompatibleConfig, request_id: str) -> _FakeSocket:
        return socket

    provider = OpenAICompatibleSTTProvider(
        _config(stt_model_id="s", stt_realtime_model="live"), connector=connector
    )
    assert isinstance(provider, StreamingSTTProvider)
    async with provider.open_stream(language=HINDI, sampling_rate=16000, request_id="r") as stream:
        await stream.send_audio(b"\x00\x00" * 160)
        await stream.finish()
        events = [(event.kind, event.text) async for event in stream.events()]

    assert events == [("partial", "नम"), ("partial", "नमस्ते"), ("final", "नमस्ते")]
    assert [message["type"] for message in socket.sent] == [
        "session.update",
        "input_audio_buffer.append",
        "input_audio_buffer.commit",
    ]
    assert socket.closed


def test_stt_is_not_a_streaming_provider_without_a_realtime_model() -> None:
    provider = OpenAICompatibleSTTProvider(_config(stt_model_id="s"))
    assert not isinstance(provider, StreamingSTTProvider)


def test_resampler_keeps_state_across_chunks() -> None:
    resampler = Resampler(16000)
    pcm = b"\x10\x00" * 1600
    output = b"".join(resampler.convert(pcm[i : i + 333]) for i in range(0, len(pcm), 333))
    assert abs(len(output) // 2 - 2400) <= 2
    assert set(array("h", output)) == {16}
