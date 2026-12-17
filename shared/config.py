import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

# LLM providers, models and keys: see config/llm.toml and core/llm (the only way to call an LLM).

FB_PAGE_ID = os.getenv("FB_PAGE_ID")
IG_USER_ID = os.getenv("IG_USER_ID")
META_PAGE_ACCESS_TOKEN = os.getenv("META_PAGE_ACCESS_TOKEN")
X_USERNAME = os.getenv("X_USERNAME")
X_PASSWORD = os.getenv("X_PASSWORD")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# Only this Telegram user may control the bot. Unset = bot refuses to start.
_owner_raw = (os.getenv("OWNER_TELEGRAM_ID") or "").strip()
OWNER_TELEGRAM_ID = int(_owner_raw) if _owner_raw.isdigit() else None

# Using string parsing in case DRY_RUN is in .env, otherwise default to True
DRY_RUN = os.getenv("DRY_RUN", "false").lower() in ("true", "1", "yes")

# Paths
STATE_DIR = BASE_DIR / "agents" / "social_agent" / "state"
TEMPLATES_DIR = BASE_DIR / "agents" / "social_agent" / "templates"
HISTORY_FILE_PATH = STATE_DIR / "history.json"
# X login cookies: kept with the other login sessions in data/secrets (see core/secrets.py)
STATE_FILE_PATH = BASE_DIR / "data" / "secrets" / "x_cookies.json"
OUTPUT_DIR = STATE_DIR / "output"
