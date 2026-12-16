> [!NOTE]
> **Chronos v1 is back in active development.** It is being cleaned up and hardened in place: owner-only access, honest CI, lighter dependencies, and logic moved out of the Telegram layer. See [docs/RECOVERY_PLAN.md](docs/RECOVERY_PLAN.md).

<div align="center">

<img src="assets/banner.jpg" alt="Chronos Banner" width="100%"/>

# Chronos: Autonomous Multi-Agent Operating System

**A personal multi-agent system: gold-market scanner, job finder, social publisher and chat assistant, supervised from Telegram.**

[![Python Version](https://img.shields.io/badge/Python-3.11+-blue.svg?style=for-the-badge&logo=python)](#)
[![Gemini LLM](https://img.shields.io/badge/LLM-Gemini_Pro-orange.svg?style=for-the-badge&logo=googlegemini)](#)
[![Playwright](https://img.shields.io/badge/Automation-Playwright-brightgreen.svg?style=for-the-badge&logo=playwright)](#)
[![Docker](https://img.shields.io/badge/Containerized-Docker-2496ED.svg?style=for-the-badge&logo=docker)](#)
[![License](https://img.shields.io/badge/License-MIT-purple.svg?style=for-the-badge)](#)

</div>

---

## 1. Executive Summary

**Chronos** runs a set of AI agents for one owner. Each agent does a specific job (scanning the gold market during trading sessions, finding and tailoring job applications, rendering and publishing social posts, answering chat and voice notes) and sends anything that would leave the machine to the owner for approval first.

It uses Google Gemini (with Groq as a fallback), Playwright for rendering and scraping, and runs in Docker.

---

## 2. Core Capabilities

*   **Intelligent Agent Orchestration:** Centralized command dispatch via an interactive Telegram-based GUI, facilitating human-in-the-loop (HITL) approval workflows before execution.
*   **Dynamic Headless Automation:** Integrated Playwright and Twikit engines for sophisticated UI interactions, bypass handling, and seamless content publication across diverse platforms.
*   **Resilient API Management:** Built-in load balancing and API key rotation for Google Gemini SDKs across multiple keys (e.g., Keys 1-3 on `gemini-3.1-flash-lite`, Keys 4-5 on `gemini-3.5-flash-lite`), ensuring high availability and fault tolerance while avoiding quota limits.
*   **Context-Aware Memory Systems:** JSON-backed persistent state management and circular buffering to maintain agent continuity, contextual memory, and state isolation.
*   **Containerized Portability:** Fully dockerized architecture with robust background daemon execution, ready for deployment in modern cloud environments.

---

## 3. System Architecture

The ecosystem relies on an event-driven orchestration layer that securely delegates tasks to specialized agent pipelines while maintaining centralized memory logic.

```mermaid
graph TD
    %% Main Components
    MO["🧠 Master Orchestrator<br/>(Command Dispatch & HITL Review)"]
    
    %% Sub-Agents
    SA["🌐 Media & Social Agent<br/>(Content Synthesis & Publishing)"]
    FA["📈 Markets Agent<br/>(Strategy Setups, News & Risk Guard)"]
    JA["💼 Job Seeking Agent<br/>(Profile Synthesis & CV Tailoring)"]
    CA["🤖 General AI Chatbot<br/>(Multimodal Voice & Text)"]

    MO -- "Asynchronous Dispatch" --> SA
    MO -- "Asynchronous Dispatch" --> FA
    MO -- "Asynchronous Dispatch" --> JA
    MO -- "Asynchronous Dispatch" --> CA

    %% Memory Module
    MEM[("🗄️ Persistent Memory Layer<br/>(State & History Buffer)")]
    SA <--> MEM

    %% Social Agent Internal Flow
    subgraph "Media Processing Pipeline"
        CR["🔀 Content Router"]
        SA --> CR
        
        %% Paths
        PathA["🖼️ Static Renderer<br/>(Headless Playwright Canvas)"]
        PathB["🎬 Video Compositor<br/>(MoviePy Engine)"]
        
        CR --> PathA
        CR --> PathB
        
        %% Publishers
        Pubs["🚀 Automated Distribution Network<br/>(X/Twitter, Meta Graph API)"]
        
        PathA --> Pubs
        PathB --> Pubs
    end
```

---

## 4. Sub-Agent Topologies

> **These agents mirror the author's own day:** content for a trading audience, gold trading, a job search and an inbox. You don't have to use them as they are. Turn off the ones you don't need, change their prompts and settings, or add an agent of your own for your routine. A guide for writing your own agent is planned for v1.1.

### 4.1 Master Orchestrator Layer
The central nerve center (`orchestrator/`) managing state and human-in-the-loop (HITL) interactions.
*   **Interactive Review Pipeline:** All agents generate standardized payloads (drafts, configurations, operational metadata). The Orchestrator surfaces these via inline dashboards for human validation (`✅ Approve`, `✏️ Edit`, or `🔄 Reject`) before executing network requests.
*   **Manual & Custom Generation:** Full support for manual text, photo, and custom video posts with explicit prompt states for custom captions and hashtags.
*   **Unified Action Buttons:** Streamlined multi-step background flows into single clicks (e.g., "Tailor CV & Cover Letter" runs parallel web scrapers, LLM agents, and PDF generators concurrently).
*   **Media Ingestion & Processing:** Native support for URL parsing, segmented video clipping via `yt-dlp` (e.g., `/clip [url] [start] [end]`), and asset routing to the appropriate agent template directories.

### 4.2 Media & Social Operations Agent
An autonomous media synthesis and distribution pipeline (`agents/social_agent/`).
*   **Render Engine:** Utilizes headless Playwright to populate HTML/Tailwind templates, generating high-resolution (1080x1350) canvas assets.
*   **Compositing Engine:** Integrates `moviepy` for vertical video synthesis, appending dynamic metadata (e.g., HTML text cards) to segmented base templates.
*   **Distribution Modules:** Manages authenticated session states (`state.json`) and access tokens to interface securely with X (Twikit) and the Meta Graph API.
*   **State Management:** Implements a fixed-size circular buffer to maintain emotional state vectors and prevent repetitive processing.

### 4.3 Analytical & Workflow Agents

#### 4.3.1 Markets Agent
A market consultant for forex pairs, gold, indices and crypto. It answers "how does the market look?" and "is my entry good?". **It never places trades.**
*   **Your strategy, applied by code:** the strategy is a settings file (`config/strategy.example.toml` ships the author's SMC model). Code finds the patterns (swings, break of structure, change of character, fair value gaps, order blocks, liquidity sweeps) and builds every level: entries, stop and targets. The AI only explains a setup in plain words; it never sets a price.
*   **Risk guard:** 1% account risk at most, split across the entries and sized for each symbol in your account currency (`config/markets.toml`), with at least 1:2 reward to risk on the final target.
*   **News calendar:** high-impact events for the symbol's currencies pause new orders.
*   **Session-gated scans:** the scheduler scans only in the strategy's windows (London and New York opens by default) and sends each setup once.
*   **Journal:** every setup shown, replayed from later candles, with results in R and a two-loss-a-day circuit breaker (`/journal`).
*   **Commands:** `/check_market SYMBOL`, `/check_entry XAUUSD buy 2650 sl 2645 tp 2665`, `/journal`.

#### 4.3.2 Job Seeking Agent
An automated career manager that acts as your personal job-seeking proxy.
*   **Profile Synthesizer:** Scrapes and merges your GitHub, LinkedIn, and base Resume into a master JSON profile using Gemini.
*   **Automated CV & Cover Letter Tailoring:** Uses Playwright to scrape a target job description URL, deeply analyzes the requirements, and instantly tailors your CV and Cover Letter to match.
*   **Dynamic Formatting:** Generates premium, ATS-friendly PDFs using headless HTML rendering, automatically pulling the target company's brand color (with luminance-safety checks) and naming the files dynamically.

#### 4.3.3 General AI Chatbot Agent
A multimodal assistant that goes through the LLM gateway like every other agent.
*   **Voice notes and photos:** `.ogg`, `.wav`, `.mp3` and `.m4a` voice notes, and JPEG or PNG photos, are sent inline to a provider that can read them (Gemini by default; set `inputs` per provider in `config/llm.toml`).
*   **Contextual Memory & Personas:** Maintains rolling user memory buffers and injects dynamic bio context (e.g., student background, tech stack, Trajour project, XAUUSD trading rules) into the "Standard" persona.
*   **Visual Analysis:** Allows direct image uploads for vision-based reasoning.

---

## 5. Technical Specifications & Setup

### 5.1 System Requirements
*   Python 3.11 or higher
*   Docker & Docker Compose (for containerized deployments)
*   Playwright dependencies

### 5.2 Environment Configuration
System configuration relies on environment variables. Create a `.env` file in the project root:

```env
# AI Model Configuration (Supports Key Rotation & Load Balancing)
# You can define up to 5 keys to distribute requests across Gemini 3.1/3.5 models.
GEMINI_API_KEY_1="primary_api_key_1"
GEMINI_API_KEY_2="secondary_api_key_2"
GEMINI_API_KEY_3="secondary_api_key_3"
GEMINI_API_KEY_4="secondary_api_key_4"
GEMINI_API_KEY_5="secondary_api_key_5"

# Authentication Credentials
X_USERNAME="service_account_username"
X_PASSWORD="service_account_password"

# API Integration Tokens
FB_PAGE_ID="meta_page_id"
IG_USER_ID="meta_ig_user_id"
META_PAGE_ACCESS_TOKEN="long_lived_access_token"

# Orchestrator Configuration
TELEGRAM_BOT_TOKEN="secure_bot_token"
```

### 5.3 Your profile

Everything about the person Chronos works for lives in one file, not in the code: contact details, career history (used by the job agents), chat personas, and which data sources it may read.

```bash
cp config/profile.example.toml config/profile.toml
```

Edit `config/profile.toml` with your own details. It is git-ignored, so it can't be committed by accident. To keep it elsewhere, set `CHRONOS_PROFILE=/path/to/profile.toml`. Without a profile, Chronos runs with the example one and logs a warning.

Private GitHub repositories are left out of prompts unless you set `github_include_private = true` under `[sources]`.

To switch an agent off, list its name under `[agents] disabled` (`social`, `jobs`, `markets`, `daily_updates`, `chat`). It disappears from the Telegram menu.

Check your setup before starting the bot. This lists what's ready and what's missing, without printing any keys:

```bash
uv run python -m core.doctor
```

**Adding your own agent:** each agent describes itself in `agents/<folder>/agent.toml` (name, title, order, the install groups, Python modules and `.env` keys it needs). A new folder with an `agent.toml` appears in the menu and in the doctor automatically; it opens in Telegram once it has an entry in `AGENT_ENTRIES` in the orchestrator. Until then it shows its description.

### Data

Drafts waiting for your approval, trade ideas and a record of every agent run are kept in a local SQLite database, `data/chronos.db` (git-ignored, readable only by you). They survive restarts: send `/drafts` to the bot to reopen a social draft you hadn't finished reviewing. Trade ideas expire after 2 hours. Set `CHRONOS_DATA_DIR` to keep the data elsewhere. Back it up by copying the `data/` folder.

### AI providers

Every AI call goes through one gateway configured in `config/llm.toml`. Gemini is the default; Groq, OpenRouter, OpenAI, Anthropic and local models (Ollama, LM Studio) are supported. A provider is used when its key is in `.env` (local servers need none) and it has a model name. If one fails, the next is tried.

To change models, order or limits without editing the shared file, create `config/llm.local.toml` (git-ignored) with only what you want to override:

```toml
[providers.openai]
model = "your-model-name"

[routing]
default = ["openai", "gemini"]

[routing.tasks]
"social.creator_agent" = ["ollama", "gemini"]   # per task: <agent>.<module>

[budget]
daily_calls_per_agent = 300
```

Each call is logged (provider, model, time, size, tokens) in the local database, and each agent has a daily call limit. `uv run python -m core.doctor` shows which providers are ready and today's usage. Voice notes and images in the chat agent still need Gemini.

### Prompt-injection check (optional model)

Text from the internet (job pages, job board listings, RSS news, posts on X) is screened before it reaches the LLM, and passages that try to give it instructions are left out. Mentions that look like injection attempts get no reply draft.

By default this uses built-in pattern rules. For better accuracy, install the small local model (Apache-2.0, about 5 MB, plus the `models` install group):

```bash
uv sync --extra models
uv run python -m core.models download prompt_injection
```

Chronos never downloads models on its own unless you set `CHRONOS_AUTO_DOWNLOAD_MODELS=true`. Downloaded files are checked against the checksums in `config/models.toml`.

### 5.4 Local Development Setup

```bash
# 1. Clone the repository
git clone https://github.com/charleswereangoye/chronos-v1.git
cd chronos-v1

# 2. Install dependencies with uv (https://docs.astral.sh/uv/)
#    `bot` installs every agent the Telegram bot loads today.
#    Single agents: --extra markets | jobs | social | media
uv sync --extra bot

# 3. Install the headless browser (jobs and social agents)
uv run playwright install --only-shell chromium

# 4. Launch the Orchestrator
uv run python orchestrator/telegram_orchestrator.py
```

### 5.5 Dockerized Deployment

For robust, persistent execution in production environments:

```bash
# Build the images and start the daemon services
docker-compose up -d --build

# Monitor operational logs
docker-compose logs -f chronos_bot
```

### 5.6 Session State Management
To enable secure distribution network bypasses without exposing raw credentials:
1. Export active browser session cookies in standard JSON format.
2. Deploy the cookie manifest to the secured state directory: `agents/social_agent/state/state.json`.

---

## 6. Testing & Quality Assurance

Chronos maintains a robust test suite to validate core workflows and API integrations. Ensure the virtual environment is active before running tests.

```bash
# Execute unit and integration tests
pytest test_*.py -v
```

---

## 7. License and Governance

This project is licensed under the **MIT License**. See the `LICENSE` file for full details. 

---

*Designed and engineered for scalability, security, and continuous autonomous operation.*
