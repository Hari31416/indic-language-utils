# indic-language-utils

`indic-language-utils` is a provider-neutral Python library for Indic text and speech processing. It unifies language detection, translation, transliteration, script identification, and speech tools under a single, standardized interface, abstracting local and cloud engines so you can switch providers without rewriting code.

[![PyPI version](https://img.shields.io/pypi/v/indic-language-utils)](https://pypi.org/project/indic-language-utils/)
[![Downloads](https://pepy.tech/badge/indic-language-utils)](https://pepy.tech/projects/indic-language-utils)
[![Python](https://img.shields.io/pypi/pyversions/indic-language-utils)](https://pypi.org/project/indic-language-utils/)
[![License](https://img.shields.io/pypi/l/indic-language-utils)](https://github.com/Hari31416/indic-language-utils/blob/main/LICENSE)
[![CI](https://github.com/Hari31416/indic-language-utils/actions/workflows/ci.yml/badge.svg)](https://github.com/Hari31416/indic-language-utils/actions/workflows/ci.yml)

## Key Features

- Provider Neutrality: Code against high-level capability interfaces. Swap, configure, or chain providers without changing text processing or domain code.
- Text Translation: Translate plain text or complex Markdown documents across 22 scheduled Indian languages and English.
- Text Language Detection: Identify languages using offline FastText classification (`lid.176.ftz`) or cloud inference pipelines via Bhashini.
- Transliteration: Convert between Roman script and native Indic scripts via Bhashini or Aksharamukha.
- Speech to text: Transcribe audio with Bhashini, Sarvam, Gnani, local Faster-Whisper, or keyless Google Speech.
- Text to speech: Generate audio with Bhashini, Sarvam, Gnani, Navana, or Edge TTS and pass model-specific voice settings.
- Script Identification: Fast, zero-dependency Unicode script identification across 12+ Indic scripts and Latin.
- Document and Code Protection: Structural pre-processors and post-processors protect headings, bullet markers, inline code spans, URLs, and code blocks from neural translation corruption.
- Resilient Execution: Automatic multi-provider fallback routing, bounded concurrency limits per provider, and exponential backoff retries with jitter.
- High-Performance Caching: In-memory LRU and multi-process SQLite caches with write-ahead logging (WAL mode) and stampede protection.
- Canonical Normalization: Shared language registry recognizing all 22 Eighth Schedule Indian languages plus English, mapping aliases and regional codes to BCP 47.
- Localization Catalogs: Match reviewed human translations for critical UI strings before dispatching to neural engines.

## Getting started

Install the core package with `pip install indic-language-utils`. Provider selection is explicit,
and local detection requires an optional extra. The
[installation and quick start guide](docs/getting-started.md) covers a credential-free setup,
Bhashini configuration, and the first detection and translation calls.

### Quick start with a coding agent

The [integration skill](https://raw.githubusercontent.com/Hari31416/indic-language-utils/main/skills/indic-language-utils/SKILL.md)
gives a coding agent installation steps, first calls, and provider choices. Point your agent to
the raw skill file when asking it to add an Indian-language feature to your project:

```text
Use https://raw.githubusercontent.com/Hari31416/indic-language-utils/main/skills/indic-language-utils/SKILL.md to add translation to this project.
```

You can also install the skill into your project with the [skills CLI](https://github.com/vercel-labs/skills):

```bash
npx skills add Hari31416/indic-language-utils --skill indic-language-utils
```

## Supported Providers

| Provider             | Capability                              | Mode               | Prerequisites                 |
| :------------------- | :-------------------------------------- | :----------------- | :---------------------------- |
| **Aksharamukha**     | Transliteration (120+ scripts)          | Offline / Local    | `[local-transliteration]` extra |
| **Bhashini**         | Translation, Detection, Transliteration, STT, TTS | Cloud API          | API key, Endpoint, Service ID |
| **Sarvam AI**        | Translation, Detection, STT, TTS        | Cloud API          | API key (`SARVAM_API_KEY`)    |
| **Gnani AI**         | STT, TTS                               | Cloud API          | API key (`GNANI_API_KEY`)     |
| **Navana AI**        | TTS                                     | Cloud API          | API key (`NAVANA_API_KEY`)    |
| **OpenAI-compatible** | Translation, STT, TTS                  | Any server         | Base URL, model names         |
| **FastText**         | Text Language Detection                 | Offline / Local    | `[local-tld]` extra           |
| **Faster-Whisper**   | Speech to text                          | Offline / Local    | `[stt-whisper]` extra         |
| **Google Free STT**  | Speech to text                          | Cloud (unofficial) | `[stt-google-free]` extra     |
| **Google Translate** | Translation                             | Cloud (unofficial) | `[googletrans]` extra         |
| **Microsoft Edge TTS** | Text to speech                        | Cloud (unofficial) | `[tts-edge]` extra            |

## Configuration

The library uses a tiered configuration system combining project TOML files (`.indic-language-utils.toml`), environment variables, and programmatic overrides.

Example `.indic-language-utils.toml`:

```toml
[cache]
enabled = true
backend = "sqlite"
path = ".cache/translations.sqlite3"
max_entries = 50000
ttl_seconds = 86400

[retry]
max_attempts = 3
base_delay_seconds = 0.25
max_delay_seconds = 5.0

[providers.bhashini]
endpoint = "https://dhruva-api.bhashini.gov.in/services/inference/pipeline"
translation_service_id = "default-translation-model-id"
detection_service_id = "default-tld-model-id"
transliteration_service_id = "default-transliteration-model-id"
max_concurrency = 8

[providers.sarvam]
endpoint = "https://api.sarvam.ai"
model = "sarvam-translate:v1"
stt_model_id = "saaras:v4"
tts_model_id = "bulbul:v3"
max_concurrency = 8

[providers.navana]
endpoint = "https://tts.navana.ai"
max_concurrency = 8

[routes]
translation = ["sarvam", "bhashini", "googletrans"]
text_language_detection = ["sarvam", "bhashini", "fasttext"]
transliteration = ["bhashini", "aksharamukha"]
speech_to_text = ["bhashini", "sarvam", "google_free", "faster_whisper"]
text_to_speech = ["bhashini", "sarvam", "navana", "edge_tts"]
```

Supply credentials securely through environment variables:

```bash
export BHASHINI_API_KEY="your-bhashini-api-key"
export SARVAM_API_KEY="your-sarvam-api-key"
export NAVANA_API_KEY="your-navana-api-key"
```

## Documentation

Comprehensive guides are available in the documentation site:

- [Installation and Quick Start](docs/getting-started.md): Provider setup and first calls.
- [Provider Reference](docs/provider-reference.md): Capability matrix, setup requirements, and fallback behavior.
- [Contributing a provider](docs/contributing-providers.md): Adapter contract, registration, tests, and review checklist.
- [User Guide](docs/user-guide.md): Architecture overview, core capabilities, and usage styles.
- [Translation Guide](docs/translation.md): Synchronous and asynchronous translation, Markdown preservation, and catalogs.
- [Detection Guide](docs/detection.md): Local FastText and cloud Bhashini detection, script analysis, and candidate scoring.
- [Speech to text guide](docs/stt.md): Bhashini, Sarvam, and Gnani transcription, including live streaming.
- [OpenAI-compatible endpoints](docs/openai-compatible.md): Use your own server for translation, transcription, and speech.
- [Server API](docs/server.md): FastAPI endpoints and browser WebSocket streaming.
- [STT example](examples/stt/README.md): Transcribe audio with Bhashini or Sarvam.
- [Text to speech guide](docs/tts.md): Bhashini, Sarvam, Gnani, Navana, and Edge synthesis, including live playback.
- [TTS example](examples/tts/README.md): Generate audio with Bhashini or Sarvam.
- [Configuration Reference](docs/configuration.md): Project TOML file formats, precedence rules, and environment variables.
- [Processor Pipelines](docs/processors.md): Structural processors, segment processors, and custom pipeline authoring.
- [Architecture Proposal](plans/architecture-proposal.md): Design philosophy and ecosystem review.
- [Changelog](CHANGELOG.md): Release history adhering to Keep a Changelog.

## Development

Install the locked development environment with `uv`:

```bash
uv sync --dev
uv run pre-commit install
```

Run test suite, code quality checks, and local documentation server:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest
uv build
uv run mkdocs serve
uv run mkdocs build --strict
```

## Interactive Testing Workbench

A local evaluation workbench and REST API server is included for testing translation, detection, transliteration, STT, and TTS interactively. The web assets are built from a source checkout and are not included in the Python wheel:

```bash
# Build the web interface
cd web && pnpm install && pnpm build && cd ..

# Launch the FastAPI server with static UI mounted at http://127.0.0.1:8000
uv run indic-server
```

Explore interactive API documentation at `http://127.0.0.1:8000/docs`.

## License

This project is licensed under the [MIT License](LICENSE).
