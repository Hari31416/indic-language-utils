from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from indic_language_utils.config import ProviderSettings, Settings
from indic_language_utils.errors import (
    AuthenticationError,
    ConfigurationError,
    InvalidInputError,
    UnsupportedLanguageError,
)
from indic_language_utils.languages import DEFAULT_LANGUAGE_REGISTRY
from indic_language_utils.providers import CapabilityId
from indic_language_utils.providers.factories import default_provider_factories
from indic_language_utils.providers.openai_compatible import OpenAICompatibleConfig
from indic_language_utils.server.app import create_app
from indic_language_utils.translation import TranslationOptions, get_translation_client
from indic_language_utils.translation.openai_compatible import language_name
from indic_language_utils.tts import get_tts_client
from indic_language_utils.tts.models import TTSOptions

from .translation_support import FakeTranslationProvider

BHOJPURI = {"languages": {"bho": "Bhojpuri"}}


def test_declared_languages_extend_the_registry() -> None:
    settings = Settings.load(env={}, overrides=BHOJPURI)
    registry = settings.language_registry()

    assert language_name(registry.normalize("bho"), registry) == "Bhojpuri"
    assert "hi" in registry
    assert "bho" not in DEFAULT_LANGUAGE_REGISTRY
    config = OpenAICompatibleConfig.from_settings(
        settings, env={"OPENAI_COMPATIBLE_ENDPOINT_URL": "http://server/v1"}
    )
    assert config.languages == {"bho": "Bhojpuri"}


@pytest.mark.parametrize("languages", [{"hi": "Hindi again"}, {"not a tag": "x"}, {"bho": ""}])
def test_invalid_languages_are_rejected(languages: dict[str, str]) -> None:
    with pytest.raises(ConfigurationError):
        Settings.load(env={}, overrides={"languages": languages})


@pytest.mark.asyncio
async def test_clients_use_declared_languages() -> None:
    settings = Settings(languages={"bho": "Bhojpuri"})
    client = get_translation_client(
        settings, additional_providers=[FakeTranslationProvider("fake")], env={}
    )
    assert client._language_registry.normalize("bho").language == "bho"
    assert get_tts_client(settings, providers=[], env={})._language_registry.normalize("bho")

    with pytest.raises(UnsupportedLanguageError):
        get_tts_client(Settings(), providers=[], env={})._language_registry.normalize("bho")


def test_server_lists_languages_from_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".indic-language-utils.toml").write_text('[languages]\nbho = "Bhojpuri"\n')
    monkeypatch.chdir(tmp_path)

    languages = TestClient(create_app()).get("/api/languages").json()["languages"]

    assert any(item["name"] == "Bhojpuri" and item["code"] == "bho" for item in languages)


def _extra_settings(extra: object = None, **provider: object) -> Settings:
    options = {"extra_languages": ["bho"] if extra is None else extra}
    names = ("bhashini", "sarvam", "gnani", "navana", "edge_tts", "googletrans", "google_free")
    return Settings(
        languages={"bho": "Bhojpuri"},
        providers={name: ProviderSettings(options=options, **provider) for name in names},  # type: ignore[arg-type]
    )


ENV = {
    "BHASHINI_API_KEY": "x",
    "BHASHINI_ENDPOINT_URL": "https://bhashini.test",
    "BHASHINI_TRANSLATION_SERVICE_ID": "m",
    "BHASHINI_TRANSLITERATION_SERVICE_ID": "m",
    "BHASHINI_STT_MODEL_ID": "m",
    "BHASHINI_TTS_MODEL_ID": "m",
    "SARVAM_API_KEY": "x",
    "SARVAM_STT_MODEL_ID": "m",
    "SARVAM_TTS_MODEL_ID": "m",
    "GNANI_API_KEY": "x",
    "NAVANA_API_KEY": "x",
}


def _built(settings: Settings, capability: CapabilityId) -> dict[str, bool]:
    tag = settings.language_registry().normalize("bho")
    return {
        provider.identity.provider: next(
            item for item in provider.capabilities if item.capability == capability
        ).supports(source=tag)
        for provider in default_provider_factories().build(capability, settings, ENV)
    }


@pytest.mark.parametrize(
    "capability",
    [
        CapabilityId.TRANSLATION,
        CapabilityId.TRANSLITERATION,
        CapabilityId.SPEECH_TO_TEXT,
        CapabilityId.TEXT_TO_SPEECH,
    ],
)
def test_every_provider_accepts_extra_languages_only_when_opted_in(
    capability: CapabilityId,
) -> None:
    opted_in = _built(_extra_settings(), capability)
    assert opted_in and all(opted_in.values())
    # Aksharamukha declares no language list, so it always accepts.
    default = _built(_extra_settings(extra=[]), capability)
    assert [name for name, accepts in default.items() if accepts] in ([], ["aksharamukha"])


def test_extra_languages_can_be_limited_to_a_capability() -> None:
    settings = _extra_settings(extra={"translation": ["bho"]})

    assert _built(settings, CapabilityId.TRANSLATION)["sarvam"]
    assert not _built(settings, CapabilityId.TEXT_TO_SPEECH)["sarvam"]


@pytest.mark.parametrize("extra", [["xyz"], "bho", {"speech": ["bho"]}])
def test_invalid_extra_languages_are_rejected(extra: object) -> None:
    with pytest.raises(ConfigurationError, match="extra_languages"):
        _built(_extra_settings(extra=extra), CapabilityId.TEXT_TO_SPEECH)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("capability", "name"),
    [
        (CapabilityId.TRANSLATION, "bhashini"),
        (CapabilityId.TRANSLATION, "sarvam"),
        (CapabilityId.SPEECH_TO_TEXT, "bhashini"),
        (CapabilityId.SPEECH_TO_TEXT, "sarvam"),
        (CapabilityId.SPEECH_TO_TEXT, "gnani"),
        (CapabilityId.TEXT_TO_SPEECH, "bhashini"),
        (CapabilityId.TEXT_TO_SPEECH, "sarvam"),
        (CapabilityId.TEXT_TO_SPEECH, "gnani"),
        (CapabilityId.TEXT_TO_SPEECH, "navana"),
    ],
)
async def test_extra_language_reaches_the_service(
    capability: CapabilityId, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[bytes] = []

    async def send(self: httpx.AsyncClient, request: httpx.Request, **_: object) -> httpx.Response:
        sent.append(await request.aread())
        # Every request is refused: reaching this point is what matters.
        return httpx.Response(401, json={}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    settings = _extra_settings()
    tag = settings.language_registry().normalize("bho")
    provider = next(
        item
        for item in default_provider_factories().build(capability, settings, ENV)
        if item.identity.provider == name
    )

    # Gnani STT reports a refused key as invalid input.
    with pytest.raises((AuthenticationError, InvalidInputError)):
        if capability == CapabilityId.TRANSLATION:
            await provider.translate_batch(  # type: ignore[attr-defined]
                ("x",),
                source=DEFAULT_LANGUAGE_REGISTRY.normalize("en"),
                target=tag,
                options=TranslationOptions(),
                request_id="r",
            )
        elif capability == CapabilityId.SPEECH_TO_TEXT:
            await provider.transcribe_batch(  # type: ignore[attr-defined]
                (b"RIFF",),
                language=tag,
                audio_format="wav",
                sampling_rate=16000,
                request_id="r",
            )
        else:
            await provider.synthesize_batch(  # type: ignore[attr-defined]
                ("x",), language=tag, options=TTSOptions({"voice": "v"}), request_id="r"
            )

    assert any(b"bho" in body for body in sent)
