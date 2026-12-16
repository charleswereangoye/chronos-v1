# Small models for Chronos

Researched 2026-12-16. The idea is the one NudeNet proves: **a small model trained for one job, running on the CPU in milliseconds, often beats a big LLM at that job**. It costs nothing per call, works offline, and gives the same answer every time.

Each entry below replaces a Gemini call, a keyword rule, or adds a check Chronos doesn't have. Licenses and sizes come from the model cards and need a final check before shipping (see "Rules").

## Shortlist, by where it helps

### Safety (protects your accounts and your data)

| # | Job in Chronos | Today | Small model | License | Size |
|---|---|---|---|---|---|
| 1 | Stop instructions hidden in scraped job pages and news from steering Gemini (prompt injection) | Nothing | [bert-tiny-injection-detector](https://huggingface.co/marklkelly/bert-tiny-injection-detector/blob/main/README.md) (distilled from ProtectAI's DeBERTa); stronger: [ProtectAI deberta-v3-small v2](https://huggingface.co/protectai/deberta-v3-small-prompt-injection-v2) | Apache-2.0 | ~4 MB INT8 / ~140M |
| 2 | Check every image and video frame before a post reaches your approval inbox (TikTok/YouTube clips, meme templates, photos) | Nothing | GantMan NSFW classifier (already in DOPE as `nsfw.tflite`); stronger: [Falconsai nsfw_image_detection](https://pypi.org/project/nsfwpy-onnx/) / [AdamCodd vit-base](https://huggingface.co/AdamCodd/vit-base-nsfw-detector/tree/main/onnx) | MIT / Apache-2.0 | 16.6 MB / ~90 MB INT8 |
| 3 | Remove phone numbers, emails, IDs from text before it's sent to Gemini or written to logs (chat, CV, cover letters) | Nothing | [Cisco PII Scanner](https://blogs.cisco.com/ai/introducing-pii-scanner-detecting-more-useful-identifiers-at-a-fraction-of-the-cost) or [GLiNER2-PII](https://build.nvidia.com/fastino/gliner2-pii/modelcard) | Apache-2.0 | small / 0.3B |
| 4 | Flag toxic or insulting captions and replies before posting | Nothing | [Detoxify](https://huggingface.co/unitary/toxic-bert/resolve/main/README.md) | Apache-2.0 | BERT-base (~110M) |

### Understanding (makes the agents smarter)

| # | Job in Chronos | Today | Small model | License | Size |
|---|---|---|---|---|---|
| 5 | Match jobs to your profile; search chat memory by meaning | Keyword lists + one Gemini prompt (`job_scraper.py`) | [Bekko embedding a25m](https://huggingface.co/hotchpotch/bekko-embedding-v1-a25m) or [LEAF mdbr-leaf-ir](https://mongodb.com/company/blog/engineering/leaf-distillation-state-of-the-art-text-embedding-models) | MIT / Apache-2.0 | 25M / 23M |
| 6 | Pull skills, company, salary, location out of job posts; names and events out of news | Gemini prompts | [GLiNER small](https://github.com/urchade/GLiNER) (zero-shot: you name the labels) or [NuNER Zero](https://huggingface.co/collections/numind/nunerzero-zero-shot-ner) | Check per checkpoint / MIT | ~50M / 0.4B |
| 7 | Read text inside images: chart screenshots, meme templates, scanned CVs | Gemini vision | [RapidOCR](https://github.com/RapidAI/RapidOCR) with PP-OCRv6 tiny models | Apache-2.0 | 1.5M–34M |
| 8 | Market-news sentiment for the forex and social agents | A second Gemini call per headline (`research_agent.py`) | **Train our own** (see below). FinBERT is CC BY-NC-SA ([source](https://huggingface.co/cervine/finbert)), which an MIT project can't ship | Ours (MIT) | ~5–20 MB |

### Voice

| # | Job in Chronos | Today | Small model | License | Size |
|---|---|---|---|---|---|
| 9 | Voice notes to text | Gemini audio upload | faster-whisper (Whisper tiny/base) | MIT | 40–150 MB |
| 10 | Narration for reels | none in v1 | Kokoro (82M) or KittenTTS (~25 MB) | Apache-2.0 | 25–330 MB |
| 11 | Cut silence from voice notes and reel audio | Nothing | [Silero VAD](https://raw.githubusercontent.com/snakers4/silero-vad/v6.2.3/README.md) | MIT or CC BY-NC (the official pages disagree; check before use) | ~2 MB |

### Our own, trained on Chronos data

Same idea as NudeNet, but trained by us (Phase 7 in the plan): setup scorer, volatility model, intent router, job relevance, post performance, and the news-sentiment model in #8.

## Order to build

1. **Prompt-injection check (#1).** 4 MB, closes a real security gap: job pages and RSS news are fed straight into Gemini today.
2. **Image safety gate (#2).** Protects the Instagram, Facebook and X accounts from one bad frame in a clip.
3. **Embeddings (#5).** Better job matches and memory search, and the base for the intent router.
4. **PII scrub (#3)**, then OCR (#7), extraction (#6), voice (#9–11), toxicity (#4).

## How they fit the code (one pattern for all)

```
core/models/
  registry.yaml      # name, version, URL, SHA-256, license, size, task
  loader.py          # downloads on first use into data/models/, checks the hash
  base.py            # Detector protocol: check(input) -> Verdict(label, score, model, version)
core/safety/
  injection.py  images.py  pii.py  toxicity.py
```

- **Weights are never committed to git.** They download once into the ignored `data/models/` folder, with a checksum check. The repo stays small and each model keeps its own license.
- **Optional install group** `chronos[models]` (onnxruntime + tokenizers). Without it, every check falls back to today's behaviour and says so in the logs.
- **Every verdict is logged** with model name and version, so a false alarm can be traced and the threshold tuned. This is the same approach as DOPE's per-label thresholds.
- **Thresholds live in config**, with tests that pin the known good and bad examples, like `ImageDecisionTest` in DOPE.

## Rules

- **License gate in CI:** `registry.yaml` must list each model's license, and CI fails on anything outside an allowlist (MIT, Apache-2.0, BSD). That keeps AGPL models (NudeNet, Ultralytics YOLO) and non-commercial ones (FinBERT, possibly Silero) out of the open-source project automatically. Users can still plug those in themselves.
- **Check each model card before adding it**: the license of the weights (not just the code), the training data terms, and the exact file size.
- **Each model ships with a small test set and a baseline**, per `docs/ENGINEERING_STANDARDS.md` section 6.
- **Models only flag and rank.** A flagged post goes to your approval inbox marked as flagged; nothing is deleted or posted automatically because of a model.
