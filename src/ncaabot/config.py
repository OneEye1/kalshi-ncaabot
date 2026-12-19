"""Application settings, loaded from environment variables / ``.env``.

All variables use the ``NCAABOT_`` prefix. See ``.env.example``.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ncaabot.marketdata.guard import validate_base_url

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NCAABOT_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db_url: str = f"sqlite:///{(PROJECT_ROOT / 'data' / 'ncaabot.db').as_posix()}"
    data_dir: Path = PROJECT_ROOT / "data"
    trading_config: Path = PROJECT_ROOT / "config" / "trading.json"  # paper-trading limits

    kalshi_base_url: str = "https://external-api.kalshi.com/trade-api/v2"
    kalshi_max_rps: float = Field(default=8.0, gt=0, le=20)
    kalshi_timeout_s: float = Field(default=15.0, gt=0)
    kalshi_max_retries: int = Field(default=4, ge=0, le=10)

    paper_starting_balance: Decimal = Field(default=Decimal("83.54"), gt=0)

    log_level: str = "INFO"

    odds_api_key: SecretStr | None = None
    cbbd_api_key: SecretStr | None = None

    @field_validator("kalshi_base_url")
    @classmethod
    def _check_kalshi_url(cls, v: str) -> str:
        return validate_base_url(v)

    @field_validator("data_dir")
    @classmethod
    def _resolve_data_dir(cls, v: Path) -> Path:
        return v if v.is_absolute() else PROJECT_ROOT / v

    @field_validator("db_url")
    @classmethod
    def _resolve_sqlite_path(cls, v: str) -> str:
        # Make relative SQLite paths relative to the project root, not the CWD.
        prefix = "sqlite:///"
        if v.startswith(prefix) and v != "sqlite:///:memory:":
            p = Path(v[len(prefix) :])
            if not p.is_absolute():
                return prefix + (PROJECT_ROOT / p).as_posix()
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
