from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent
load_dotenv(ROOT_DIR / ".env")

RESULTS_DIR = ROOT_DIR / "results"
RAW_POSTS_PATH = RESULTS_DIR / "raw_posts.jsonl"
STATE_PATH = RESULTS_DIR / "state.json"
LATEST_PATH = RESULTS_DIR / "latest.json"
REPORT_PATH = RESULTS_DIR / "report.csv"
KEYWORDS_PATH = ROOT_DIR / "keywords.txt"

RSS_URL = os.getenv("RSS_URL", "https://rss.nodeseek.com/").strip()
FRESHNESS_HOURS = float(os.getenv("FRESHNESS_HOURS", "24"))
STATE_RETENTION_HOURS = float(os.getenv("STATE_RETENTION_HOURS", "48"))
RAW_POSTS_RETENTION_HOURS = float(os.getenv("RAW_POSTS_RETENTION_HOURS", "48"))
REPORT_RETENTION_HOURS = float(os.getenv("REPORT_RETENTION_HOURS", "120"))
STATE_MAX_ENTRIES = int(os.getenv("STATE_MAX_ENTRIES", "20000"))
POLL_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", "60"))
RUN_WINDOW_SEC = int(os.getenv("RUN_WINDOW_SEC", "0"))

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "deepseek/deepseek-chat").strip()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()


def _csv_values(name: str, default: str) -> tuple[str, ...]:
    raw = os.getenv(name, default)
    values: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        item = part.strip()
        key = item.casefold()
        if item and key not in seen:
            values.append(item)
            seen.add(key)
    return tuple(values)


ALLOWED_DEAL_TYPES = _csv_values("ALLOWED_DEAL_TYPES", "Продажа")
BLOCKED_CATEGORIES = tuple(
    item.casefold()
    for item in _csv_values(
        "BLOCKED_CATEGORIES",
        "carpool,daily,review,tech,expose,photo-share",
    )
)
SEED_ON_EMPTY_STATE = os.getenv("SEED_ON_EMPTY_STATE", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
STATE_GIST_ID = os.getenv("STATE_GIST_ID", "").strip()
STATE_GIST_TOKEN = os.getenv("STATE_GIST_TOKEN", "").strip()

HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "15"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "5"))
RETRY_BASE_DELAY = float(os.getenv("RETRY_BASE_DELAY", "2"))
DOC_TEXT_LIMIT = int(os.getenv("DOC_TEXT_LIMIT", "3000"))

USER_AGENT = os.getenv(
    "HTTP_USER_AGENT",
    "KamiScout/1.0 (+https://rss.nodeseek.com/; RSS monitor)",
).strip()

OPENROUTER_HEADERS = {
    "HTTP-Referer": "https://localhost/kamiscout",
    "X-Title": "KamiScout",
}


def telegram_enabled() -> bool:
    return bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)
