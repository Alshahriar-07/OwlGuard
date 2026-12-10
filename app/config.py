"""Environment configuration.

Secrets are read from the environment (optionally seeded from a local ``.env``
that is git-ignored). Nothing in this module is ever logged.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_DOTENV_LOADED = False


def _load_dotenv() -> None:
    """Load a local .env file if present. Already-set variables win."""
    global _DOTENV_LOADED
    if _DOTENV_LOADED:
        return
    _DOTENV_LOADED = True
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.is_file():
        return
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:  # pragma: no cover - unreadable .env is not fatal
        pass


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    port: int = 8000
    log_level: str = "INFO"
    rule_compiler_api_key: str = ""
    rule_compiler_base_url: str = ""
    rule_compiler_model: str = ""
    rule_compiler_timeout_seconds: float = 6.0
    rule_compiler_strict: bool = False
    gap_timeout_ms_default: int = 1500
    max_body_bytes: int = 5 * 1024 * 1024

    @property
    def llm_available(self) -> bool:
        return bool(
            self.rule_compiler_api_key
            and self.rule_compiler_base_url
            and self.rule_compiler_model
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    _load_dotenv()
    try:
        port = int(os.environ.get("PORT", "8000") or "8000")
    except ValueError:
        port = 8000
    return Settings(
        port=port,
        log_level=(os.environ.get("LOG_LEVEL", "INFO") or "INFO").upper(),
        rule_compiler_api_key=os.environ.get("RULE_COMPILER_API_KEY", "") or "",
        rule_compiler_base_url=os.environ.get("RULE_COMPILER_BASE_URL", "") or "",
        rule_compiler_model=os.environ.get("RULE_COMPILER_MODEL", "") or "",
        rule_compiler_timeout_seconds=min(
            6.0, max(0.5, _env_float("RULE_COMPILER_TIMEOUT_SECONDS", 6.0))
        ),
        rule_compiler_strict=_env_bool("RULE_COMPILER_STRICT", False),
        gap_timeout_ms_default=int(
            _env_float("GAP_TIMEOUT_MS_DEFAULT", 1500.0)
        ),
        max_body_bytes=max(
            1024, int(_env_float("MAX_BODY_BYTES", 5 * 1024 * 1024.0))
        ),
    )


def configure_logging() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # Never let HTTP client libraries log headers (they may hold API keys).
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
