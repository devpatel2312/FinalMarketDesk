"""Settings: secrets from .env, everything else from config/recorder.toml.

Secrets (PHONE_NO, MPIN, NUBRA_TOTP_SECRET, alert tokens, API_KEY) are never logged or
returned by the API. `Settings.public()` is the only view that leaves the process.
"""
from __future__ import annotations

import base64
import binascii
import os
import tomllib
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")


class ConfigError(RuntimeError):
    """Raised at startup with a message meant for a human."""


def _t(s: str) -> time:
    hh, mm, *ss = (int(x) for x in s.split(":"))
    return time(hh, mm, ss[0] if ss else 0)


@dataclass
class Settings:
    # .env
    phone_no: str = ""
    mpin: str = ""
    totp_secret: str = ""
    nubra_env: str = "PROD"
    use_mock: bool = False
    host: str = "127.0.0.1"
    port: int = 8000
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    alert_webhook_url: str = ""
    api_key: str = ""            # if set: required to VIEW anything
    admin_key: str = ""          # if set: required to CHANGE anything (schedules); viewing stays open
    clickhouse_url: str = ""
    # config/recorder.toml
    cfg: dict = field(default_factory=dict)

    # ---------------------------------------------------------------- derived
    @property
    def env(self) -> str:
        """Tag written on every row / WAL segment / cache. MOCK never mixes with PROD/UAT."""
        return "MOCK" if self.use_mock else self.nubra_env

    @property
    def data_dir(self) -> Path:
        d = Path(os.getenv("DATA_DIR", ROOT / "data")) / self.env
        d.mkdir(parents=True, exist_ok=True)
        return d

    def c(self, *path, default=None):
        node = self.cfg
        for p in path:
            if not isinstance(node, dict) or p not in node:
                return default
            node = node[p]
        return node

    @property
    def session_open(self) -> time:
        return _t(self.c("india", "record_start", default="09:15"))

    @property
    def session_close(self) -> time:
        return _t(self.c("india", "record_end", default="15:30"))

    def public(self) -> dict:
        return {"env": self.env, "nubra_env": self.nubra_env, "mock": self.use_mock,
                "totp_auto": bool(self.totp_secret), "auth_required": bool(self.api_key), "admin_required": bool(self.admin_key),
                "alerts": {"telegram": bool(self.telegram_bot_token), "webhook": bool(self.alert_webhook_url)},
                "session": [str(self.session_open), str(self.session_close)]}


def validate_totp_secret(secret: str) -> None:
    s = secret.strip().replace(" ", "").upper()
    s += "=" * (-len(s) % 8)
    try:
        raw = base64.b32decode(s, casefold=True)
    except (binascii.Error, ValueError) as e:
        raise ConfigError("NUBRA_TOTP_SECRET is not valid Base32 (letters A-Z and digits 2-7). "
                          "Copy the secret shown when you enabled TOTP, not a 6-digit code.") from e
    if len(raw) < 10:
        raise ConfigError("NUBRA_TOTP_SECRET is too short to be a TOTP secret (need >= 16 Base32 chars).")


def validate(s: Settings) -> None:
    if s.nubra_env not in ("PROD", "UAT"):
        raise ConfigError(f"NUBRA_ENV must be PROD or UAT, got {s.nubra_env!r}.")
    if not (1 <= s.port <= 65535):
        raise ConfigError(f"PORT must be 1-65535, got {s.port}.")
    if s.use_mock:
        return
    if not s.phone_no:
        raise ConfigError("PHONE_NO is missing in .env (needed for Nubra login; or set USE_MOCK=1).")
    if not (s.phone_no.isdigit() and len(s.phone_no) == 10):
        raise ConfigError("PHONE_NO must be the 10-digit mobile number registered with Nubra.")
    if not s.mpin:
        raise ConfigError("MPIN is missing in .env.")
    if not (s.mpin.isdigit() and len(s.mpin) == 4):
        raise ConfigError("MPIN must be exactly 4 digits.")
    if s.totp_secret:
        validate_totp_secret(s.totp_secret)


def load(env_file: str | Path | None = None, config_file: str | Path | None = None) -> Settings:
    load_dotenv(env_file or ROOT / ".env", override=False)
    g = os.getenv
    cfg_path = Path(config_file or g("RECORDER_CONFIG", ROOT / "config" / "recorder.toml"))
    cfg = tomllib.loads(cfg_path.read_text("utf-8")) if cfg_path.exists() else {}
    try:
        port = int(g("PORT", "8000"))
    except ValueError as e:
        raise ConfigError("PORT must be a number.") from e
    s = Settings(
        phone_no=g("PHONE_NO", "").strip().strip('"'), mpin=g("MPIN", "").strip().strip('"'),
        totp_secret=g("NUBRA_TOTP_SECRET", "").strip(), nubra_env=g("NUBRA_ENV", "PROD").strip().upper(),
        use_mock=g("USE_MOCK", "0").strip() == "1", host=g("HOST", "127.0.0.1"), port=port,
        telegram_bot_token=g("TELEGRAM_BOT_TOKEN", ""), telegram_chat_id=g("TELEGRAM_CHAT_ID", ""),
        alert_webhook_url=g("ALERT_WEBHOOK_URL", ""), api_key=g("API_KEY", ""), admin_key=g("ADMIN_KEY", ""),
        clickhouse_url=g("CLICKHOUSE_URL", ""), cfg=cfg)
    validate(s)
    return s
