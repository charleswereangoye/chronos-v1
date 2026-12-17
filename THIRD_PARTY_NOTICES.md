# Third-party notices

Chronos is built on other people's open-source work. This page credits it and lists the
licence each part is under. Those licences apply to those parts, not Chronos's own licence
(see [NOTICE](NOTICE)).

Checked 17 December 2026 against each project's own licence or model card. When a dependency
changes, update this page in the same pull request.

## Included in this repository

| Component | Version | Licence | Copyright | Where |
|---|---|---|---|---|
| [TradingView Lightweight Charts](https://www.tradingview.com/lightweight-charts/) | 4.2.3 | Apache-2.0 | TradingView, Inc. | `agents/markets_agent/vendor/` |

The file is unchanged and its licence sits next to it. As the library asks, charts Chronos draws
keep its TradingView attribution logo.

## Models Chronos downloads

The model files are not in this repository. Chronos downloads each one on request, from the
revision pinned in [config/models.toml](config/models.toml), and checks it against a checksum.

| Model | Used for | Licence | Credit |
|---|---|---|---|
| [bert-tiny-injection-detector](https://huggingface.co/marklkelly/bert-tiny-injection-detector) | Flags hidden instructions in text from the web | Apache-2.0 | marklkelly on Hugging Face, fine-tuned from [prajjwal1/bert-tiny](https://huggingface.co/prajjwal1/bert-tiny) |
| [all-MiniLM-L6-v2 (ONNX)](https://huggingface.co/Xenova/all-MiniLM-L6-v2) | Ranks job listings against your profile | Apache-2.0 | [sentence-transformers](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2); ONNX conversion by Xenova |
| [faster-whisper-tiny](https://huggingface.co/Systran/faster-whisper-tiny) | Transcribes voice notes on your machine | MIT | Whisper by OpenAI; CTranslate2 conversion by SYSTRAN |
| PP-OCR text detection and recognition (shipped inside `rapidocr`) | Reads text in photos and scanned PDFs | Apache-2.0 | [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) by PaddlePaddle; ONNX conversion by [RapidAI](https://github.com/RapidAI/RapidOCR) |

## Python packages

Installed by `uv` from PyPI, not shipped with Chronos. The main ones:

| Package | Used for | Licence |
|---|---|---|
| python-telegram-bot | The Telegram bot | LGPL-3.0-only |
| google-genai | Gemini, the default AI provider | Apache-2.0 |
| httpx, requests | Web requests | BSD-3-Clause, Apache-2.0 |
| pydantic | Settings and data validation | MIT |
| python-dotenv | Reading `.env` | BSD-3-Clause |
| feedparser | News feeds | BSD-2-Clause |
| numpy, scipy | Market and audio maths | BSD-3-Clause |
| playwright | Rendering CVs, post images and charts | Apache-2.0 |
| jinja2 | CV and cover-letter templates | BSD-3-Clause |
| beautifulsoup4 | Reading job pages | MIT |
| pypdf | Reading PDFs | BSD-3-Clause |
| pillow | Images | MIT-CMU |
| moviepy, imageio-ffmpeg | Reels and clips | MIT, BSD-2-Clause |
| yt-dlp | Downloading clips (`/clip`) | Unlicense |
| twifork | X (Twitter) access | MIT |
| icalendar, python-dateutil | Calendar feeds | BSD-2-Clause, Apache-2.0 or BSD |
| faster-whisper, ctranslate2 | Voice notes | MIT |
| rapidocr, opencv-python-headless | OCR | Apache-2.0 |
| onnxruntime, tokenizers | Running the small models | MIT, Apache-2.0 |
| certifi | Root certificates | MPL-2.0 |

All of these licences allow use in a project under the AGPL-3.0. To see every installed package
and its licence:

```bash
uv run python -c "from importlib import metadata as m; [print(d.metadata['Name'], '|', d.metadata.get('License-Expression') or d.metadata.get('License', '')[:40]) for d in m.distributions()]"
```

## Tools and services

- [ffmpeg](https://ffmpeg.org/) is used through `imageio-ffmpeg` and the system install. It is
  LGPL-2.1 or GPL depending on the build, and is not shipped with Chronos.
- The AI providers (Google Gemini, Groq, OpenRouter, OpenAI, Anthropic), Twelve Data, Yahoo
  Finance, Jooble, Meta and the job boards are used under their own terms of service, with your
  own accounts and keys.
