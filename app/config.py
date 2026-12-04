"""Konfiguration: YAML (sources/keywords/settings) + Umgebungsvariablen (Secrets)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.models import Settings, Source

ROOT = Path(__file__).resolve().parent.parent


def _load_env_file(path: Path) -> None:
    """Minimaler .env-Parser (nur für lokale Läufe; GitHub Actions nutzt Secrets)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


@dataclass
class Keywords:
    brands: list[str] = field(default_factory=list)
    retailers: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    negative: list[re.Pattern] = field(default_factory=list)
    category_patterns: dict[str, list[re.Pattern]] = field(default_factory=dict)
    instant: list[re.Pattern] = field(default_factory=list)
    stopwords: set[str] = field(default_factory=set)
    learned: list[str] = field(default_factory=list)   # dynamisch aus der DB

    @staticmethod
    def _rx(p: str) -> re.Pattern:
        return re.compile(p, re.IGNORECASE)

    @classmethod
    def from_dict(cls, d: dict) -> "Keywords":
        return cls(
            brands=d.get("brands", []), retailers=d.get("retailers", []), terms=d.get("terms", []),
            negative=[cls._rx(p) for p in d.get("negative_title_patterns", [])],
            category_patterns={k: [cls._rx(p) for p in v] for k, v in d.get("category_patterns", {}).items()},
            instant=[cls._rx(p) for p in d.get("instant_alerts", [])],
            stopwords={w.lower() for w in d.get("stopwords", [])},
        )


@dataclass
class Env:
    openrouter_api_key: str = ""
    openrouter_model: str = ""
    openrouter_fallback_model: str = ""
    ntfy_topic: str = ""
    ntfy_server: str = "https://ntfy.sh"
    ntfy_token: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    smtp_email: str = ""
    smtp_app_password: str = ""
    email_to: str = ""
    email_always: bool = False
    discord_webhook_url: str = ""
    youtube_api_key: str = ""
    healthchecks_url: str = ""
    notify_providers: list[str] = field(default_factory=list)
    db_path: str = ""
    dry_run: bool = False

    @classmethod
    def load(cls) -> "Env":
        g = lambda k, d="": (os.environ.get(k, d) or d).strip()  # noqa: E731
        return cls(
            openrouter_api_key=g("OPENROUTER_API_KEY"), openrouter_model=g("OPENROUTER_MODEL"),
            openrouter_fallback_model=g("OPENROUTER_FALLBACK_MODEL"),
            ntfy_topic=g("NTFY_TOPIC"), ntfy_server=g("NTFY_SERVER", "https://ntfy.sh").rstrip("/"),
            ntfy_token=g("NTFY_TOKEN"), telegram_bot_token=g("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=g("TELEGRAM_CHAT_ID"), smtp_email=g("SMTP_EMAIL"),
            smtp_app_password=g("SMTP_APP_PASSWORD"), email_to=g("EMAIL_TO") or g("SMTP_EMAIL"),
            email_always=g("EMAIL_ALWAYS").lower() in ("1", "true", "yes"),
            discord_webhook_url=g("DISCORD_WEBHOOK_URL"), youtube_api_key=g("YOUTUBE_API_KEY"), healthchecks_url=g("HEALTHCHECKS_URL"),
            notify_providers=[p.strip().lower() for p in g("NOTIFY_PROVIDERS").split(",") if p.strip()],
            db_path=g("DB_PATH", str(ROOT / "data" / "radar.sqlite")),
            dry_run=g("DRY_RUN").lower() in ("1", "true", "yes"),
        )


@dataclass
class AppConfig:
    settings: Settings
    sources: list[Source]
    keywords: Keywords
    env: Env


def load_config(config_dir: str | Path | None = None, load_dotenv: bool = True) -> AppConfig:
    if load_dotenv:
        _load_env_file(ROOT / ".env")
    cdir = Path(config_dir or os.environ.get("CONFIG_DIR") or ROOT / "config")
    settings = Settings(**(yaml.safe_load((cdir / "settings.yaml").read_text(encoding="utf-8")) or {}))
    raw_sources = (yaml.safe_load((cdir / "sources.yaml").read_text(encoding="utf-8")) or {}).get("sources", [])
    sources = [Source(**s) for s in raw_sources]
    ids = [s.id for s in sources]
    if len(ids) != len(set(ids)):
        raise ValueError("Doppelte Quellen-IDs in sources.yaml")
    keywords = Keywords.from_dict(yaml.safe_load((cdir / "keywords.yaml").read_text(encoding="utf-8")) or {})
    return AppConfig(settings=settings, sources=sources, keywords=keywords, env=Env.load())
