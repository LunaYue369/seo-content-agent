"""Configuration from environment variables (.env is loaded automatically). Per-merchant settings live in merchants/<id>/merchant.json."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")


def _env(key: str, default: str = "") -> str:
    return os.getenv(key, default)


def _env_bool(key: str, default: bool = False) -> bool:
    val = os.getenv(key, "").strip().lower()
    if not val:
        return default
    return val in ("true", "1", "yes")


def _env_int(key: str, default: int = 0) -> int:
    val = os.getenv(key, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


SLACK_BOT_TOKEN: str = _env("SLACK_BOT_TOKEN")
SLACK_APP_TOKEN: str = _env("SLACK_APP_TOKEN")

OPENAI_API_KEY: str = _env("OPENAI_API_KEY")
BLOG_MODEL: str = _env("BLOG_MODEL", "gpt-4.1")
RESEARCH_MODEL: str = _env("RESEARCH_MODEL", "gpt-4.1-mini")

ANTHROPIC_API_KEY: str = _env("ANTHROPIC_API_KEY")

DEFAULT_ROUTING: dict[str, str] = {
    "topic":    _env("MODEL_TOPIC",    "gpt-4.1-mini"),
    "research": _env("MODEL_RESEARCH", "gpt-4.1-mini"),
    "write":    _env("MODEL_WRITE",    "gpt-4.1"),
    "rewrite":  _env("MODEL_REWRITE",  "gpt-4.1"),
    "chat":     _env("MODEL_CHAT",     "gpt-4.1-mini"),
    "review":   _env("MODEL_REVIEW",   "gpt-4.1-mini"),
    "judge":    _env("MODEL_JUDGE",    "claude-sonnet-5"),
    "artist":   _env("MODEL_ARTIST",   "gpt-4.1-mini"),
    "headings": _env("MODEL_HEADINGS", "gpt-4.1-mini"),
    "channel":  _env("MODEL_CHANNEL",  "gpt-4.1-mini"),
}

VOLCENGINE_API_KEY: str = _env("VOLCENGINE_API_KEY")
SEEDREAM_MODEL: str = _env("SEEDREAM_MODEL", "doubao-seedream-4-5-251128")

DEFAULT_POST_TIMES: str = _env("POST_TIMES", "09:00,13:00,17:00")

REVIEWER_MAX_ROUNDS: int = _env_int("REVIEWER_MAX_ROUNDS", 3)
REVIEWER_MIN_SCORE: int = _env_int("REVIEWER_MIN_SCORE", 80)

EVAL_EXCERPT_MIN_CHARS: int = _env_int("EVAL_EXCERPT_MIN_CHARS", 150)
EVAL_EXCERPT_MAX_CHARS: int = _env_int("EVAL_EXCERPT_MAX_CHARS", 160)
EVAL_H2_MIN: int = _env_int("EVAL_H2_MIN", 4)
EVAL_H2_MAX: int = _env_int("EVAL_H2_MAX", 7)
EVAL_INTERNAL_LINKS_MIN: int = _env_int("EVAL_INTERNAL_LINKS_MIN", 3)
EVAL_INTERNAL_LINKS_MAX: int = _env_int("EVAL_INTERNAL_LINKS_MAX", 5)
EVAL_EXTERNAL_LINKS_MIN: int = _env_int("EVAL_EXTERNAL_LINKS_MIN", 1)
EVAL_EXTERNAL_LINKS_MAX: int = _env_int("EVAL_EXTERNAL_LINKS_MAX", 2)
EVAL_PRIMARY_KW_WINDOW_WORDS: int = _env_int("EVAL_PRIMARY_KW_WINDOW_WORDS", 100)
EVAL_H2_PHRASE_MAX_REPEAT: int = _env_int("EVAL_H2_PHRASE_MAX_REPEAT", 2)
EVAL_H2_PHRASE_MIN_WORDS: int = _env_int("EVAL_H2_PHRASE_MIN_WORDS", 3)

EVAL_HARD_GATE: bool = _env_bool("EVAL_HARD_GATE", True)

EVAL_TARGETED_FIX: bool = _env_bool("EVAL_TARGETED_FIX", True)

PREVIEW_HOST: str = _env("PREVIEW_HOST", "0.0.0.0")
PREVIEW_PORT: int = _env_int("PREVIEW_PORT", 8900)
PREVIEW_BASE_URL: str = _env("PREVIEW_BASE_URL", "http://localhost:8900")

SCRAPE_MAX_ITEMS: int = _env_int("SCRAPE_MAX_ITEMS", 30)

SLACK_UI_LANG: str = _env("SLACK_UI_LANG", "en")

TIMEZONE: str = _env("TIMEZONE", "America/Los_Angeles")

OUTPUT_DIR: Path = BASE_DIR / "output"
STORE_DIR: Path = BASE_DIR / "store"
MERCHANTS_DIR: Path = BASE_DIR / "merchants"
TEMPLATES_DIR: Path = BASE_DIR / "templates"
LOGS_DIR: Path = BASE_DIR / "logs"

for _d in (OUTPUT_DIR, STORE_DIR, LOGS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
