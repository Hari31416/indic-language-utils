# OpenAI-compatible endpoints

The `openai_compatible` provider connects translation, speech to text, and text to speech to any server that exposes OpenAI's routes. Examples are OpenAI, Groq, vLLM, or your own service. It needs no extra dependencies.

| Capability     | Route called                                  | Required setting |
| -------------- | --------------------------------------------- | ---------------- |
| Translation    | `POST /chat/completions` or `POST /translate` | `model` for chat |
| Speech to text | `POST /audio/transcriptions`                  | STT model        |
| Text to speech | `POST /audio/speech`                          | TTS model        |

Each capability is enabled only when its setting is present. Defaults follow OpenAI's limits and formats. If your server is stricter, narrow them in the settings.

## Configure

The endpoint is the base URL including the version, the same value you would pass to the OpenAI SDK as `base_url`.

```bash
export OPENAI_COMPATIBLE_ENDPOINT_URL="http://localhost:9000/v1"
export OPENAI_COMPATIBLE_API_KEY="your-key"  # omit for servers without auth
export OPENAI_COMPATIBLE_MODEL="your-chat-model"
export OPENAI_COMPATIBLE_STT_MODEL="your-stt-model"
export OPENAI_COMPATIBLE_TTS_MODEL="your-tts-model"
export OPENAI_COMPATIBLE_TTS_VOICE="alloy"
export OPENAI_COMPATIBLE_STT_REALTIME_MODEL="your-realtime-model"  # live STT only
```

The provider never reads `OPENAI_API_KEY`, so your OpenAI key is not sent to another server by accident.

The same settings in TOML, with per-language models and voices:

```toml
[providers.openai_compatible]
endpoint = "http://localhost:9000/v1"
model = "your-chat-model"
stt_model_id = "indic-transcribe-core"
tts_model_id = "indic-speak"
timeout_seconds = 60.0

[providers.openai_compatible.options]
translation_api = "chat"       # or "translate"
tts_voice = "Amit"             # fallback voice
tts_response_format = "wav"    # sent as response_format
tts_max_input_chars = 4096     # longer text is split
# stt_realtime_model = "your-realtime-model"

[providers.openai_compatible.options.tts_voices]
hi = "Kavya"
ta = "Anitha"

[routes]
translation = ["openai_compatible"]
speech_to_text = ["openai_compatible"]
text_to_speech = ["openai_compatible"]
```

API keys are read from the environment only. `OPENAI_COMPATIBLE_TRANSLATION_API`, `OPENAI_COMPATIBLE_MAX_TOKENS`, `OPENAI_COMPATIBLE_TIMEOUT_SECONDS`, and `OPENAI_COMPATIBLE_MAX_CONCURRENCY` override the matching settings.

If you already have a `[routes]` list for a capability, add `openai_compatible` to it. Without a list, it joins the default route behind the cloud providers you have configured. For TTS it comes before Edge TTS.

## Translation APIs

`translation_api = "chat"` (the default) asks the model to translate from the source language to the target language. The request omits `max_tokens` and `temperature` unless you set them in `options`.

`translation_api = "translate"` calls a custom route. It is not part of the OpenAI API.

```json
{"text": "Please bring your identity card.", "target_language": "Urdu", "max_tokens": 2048}
```

The server replies with `{"text": "..."}` and detects the source language. The adapter sends a language name, adding ` (Roman)` for Latin-script targets such as `hi-Latn`.

In both modes, a reply cut off by the token limit raises an error instead of returning partial text.

## Speech to text

Audio bytes are uploaded unchanged. OpenAI accepts flac, mp3, mp4, mpeg, mpga, m4a, ogg, wav, and webm up to 25 MB. Other servers may accept fewer and will reject the rest with their own error. The bundled HTTP server limits uploads to 10 MiB.

Timestamps are requested with `response_format=verbose_json`. Servers and models without timestamp support return none or reject the request.

## Text to speech

Input longer than `tts_max_input_chars` (default 4096, OpenAI's limit) is split at sentence ends, synthesized part by part, and joined. Lower the value if your server caps clip length, for example to a few hundred characters for a 30-second cap.

Joining works for wav, mp3, aac, opus, and pcm. Long input in another format, such as flac, raises an error before any request is sent.

`TTSOptions.parameters` values such as `voice`, `speed`, `instructions`, or `response_format` are passed through.

## Streaming

Install `indic-language-utils[streaming]` for live STT. Live TTS needs no extra.

**Text to speech.** `client.stream()` buffers text until `flush()`, then requests `response_format=pcm` and emits audio as the response arrives. OpenAI's PCM is 24 kHz, 16-bit, little-endian mono, and the web app plays it at that rate. A server that returns the whole clip at once still works, but playback starts only when the clip is ready.

**Speech to text.** Set `stt_realtime_model` to enable it. The adapter opens `<endpoint>/realtime?intent=transcription` as a WebSocket, following the [Realtime transcription API](https://developers.openai.com/api/docs/guides/realtime-transcription). Send 16-bit mono PCM at any sample rate. The adapter resamples it to 24 kHz.

The whole session is one turn, committed by `finish()`. Voice activity detection is off, so `final` arrives after you finish. Whether `partial` events arrive while you speak depends on the server. A server without a Realtime route cannot do live STT, though batch transcription still works.

## Translation and source language

OpenAI has no text translation route, so chat mode is the portable choice and it uses the source language you pass. The custom `translate` mode detects the source on the server.

## Web app and HTTP server

The provider is listed as `openai_compatible`. You can enter a base URL and key in the API keys panel, which sends them as `X-OpenAI-Compatible-Endpoint` and `X-OpenAI-Compatible-Api-Key`. When a request supplies its own endpoint, the server does not send its own `OPENAI_COMPATIBLE_API_KEY` to it.

The model names still come from the server's configuration or the request's `model_id`.
