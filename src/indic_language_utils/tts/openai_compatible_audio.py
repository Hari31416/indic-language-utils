"""Split long input for ``/audio/speech`` and join the returned clips."""

from __future__ import annotations

import io
import re
import wave

from ..errors import InvalidInputError, MalformedProviderResponseError
from ..providers import CapabilityId
from ..providers.openai_compatible import PROVIDER_ID

# Sentence ends for Latin, Devanagari, and Perso-Arabic scripts.
_SENTENCE_END = re.compile(r"(?<=[.!?\u0964\u0965\u06d4\u061f])\s+|\n+")
# Formats whose files stay valid when their bytes are placed end to end.
_APPENDABLE = frozenset({"pcm", "mp3", "aac", "opus"})
_JOINABLE = _APPENDABLE | {"wav"}


def split_text(text: str, limit: int) -> tuple[str, ...]:
    """Break text into parts of at most ``limit`` characters, preferring sentence ends."""
    if len(text) <= limit:
        return (text,)
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(text):
        sentence = sentence.strip()
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit + 1)
            cut = cut if cut > 0 else limit
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    parts: list[str] = []
    for piece in pieces:
        if parts and len(parts[-1]) + 1 + len(piece) <= limit:
            parts[-1] = f"{parts[-1]} {piece}"
        else:
            parts.append(piece)
    return tuple(parts)


def require_joinable(audio_format: str, request_id: str) -> None:
    """Fail before synthesis when several clips could not be combined."""
    if audio_format not in _JOINABLE:
        raise InvalidInputError(
            f"Long text cannot be joined as {audio_format}; use wav, mp3, or pcm",
            provider=PROVIDER_ID,
            request_id=request_id,
        )


def join_audio(clips: list[bytes], audio_format: str, request_id: str) -> bytes:
    if len(clips) == 1:
        return clips[0]
    if audio_format in _APPENDABLE:
        return b"".join(clips)
    output = io.BytesIO()
    try:
        with wave.open(output, "wb") as target:
            layout = None
            for clip in clips:
                with wave.open(io.BytesIO(clip), "rb") as source:
                    current = source.getparams()[:3]
                    if layout is None:
                        layout = current
                        target.setnchannels(current[0])
                        target.setsampwidth(current[1])
                        target.setframerate(current[2])
                    elif current != layout:
                        raise wave.Error("clips differ in channels, width, or rate")
                    target.writeframes(source.readframes(source.getnframes()))
    except (wave.Error, EOFError) as exc:
        raise MalformedProviderResponseError(
            "Speech clips could not be joined",
            provider=PROVIDER_ID,
            capability=CapabilityId.TEXT_TO_SPEECH.value,
            request_id=request_id,
        ) from exc
    return output.getvalue()
