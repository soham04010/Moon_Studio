"""Configuration loading and validation for the Studio Release Bot."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def load_dotenv(path: str | Path = ".env") -> None:
    """Minimal .env loader that never overrides existing environment variables."""
    env_path = Path(path)
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}") from exc


@dataclass
class ChannelConfig:
    """Configuration for a single monitored YouTube channel."""

    name: str
    source: str
    channel_id: str = ""
    category: str = "Release"
    color: str = ""
    enabled: bool = True
    destinations: list[str] = field(default_factory=lambda: ["discord", "telegram"])
    discord_webhook_env: str = ""
    discord_mention: str = ""
    telegram_chat_id: str = ""
    telegram_chat_id_env: str = ""
    ai_captions: bool | None = None
    notes: str = ""

    @property
    def key(self) -> str:
        """Stable config identifier even before a channel_id is resolved."""
        return self.channel_id or self.source or self.name

    def resolved_discord_webhook(self, default_webhook: str) -> str:
        if self.discord_webhook_env:
            return os.environ.get(self.discord_webhook_env, "").strip()
        return default_webhook

    def resolved_telegram_chat_id(self, default_chat_id: str) -> str:
        if self.telegram_chat_id_env:
            return os.environ.get(self.telegram_chat_id_env, "").strip()
        return (self.telegram_chat_id or default_chat_id).strip()


@dataclass
class RuntimeConfig:
    """Full resolved runtime configuration combining channels.json and env vars."""

    studio_name: str
    studio_tagline: str
    channels: list[ChannelConfig]
    max_posts_per_channel: int
    seed_on_first_run: bool
    enable_shorts_detection: bool
    ai_captions: bool
    dry_run: bool
    discord_webhook_url: str
    discord_mention: str
    telegram_bot_token: str
    telegram_chat_id: str
    llm_provider: str
    gemini_api_key: str
    gemini_model: str
    openai_api_key: str
    openai_model: str
    state_path: Path
    status_dir: Path
    config_path: Path

    @property
    def active_destinations(self) -> list[str]:
        dests: list[str] = []
        if self.discord_webhook_url or any(
            ch.discord_webhook_env and os.environ.get(ch.discord_webhook_env)
            for ch in self.channels
            if ch.enabled
        ):
            dests.append("discord")
        if self.telegram_bot_token and (
            self.telegram_chat_id
            or any(ch.resolved_telegram_chat_id("") for ch in self.channels if ch.enabled)
        ):
            dests.append("telegram")
        return dests

    @property
    def effective_llm_provider(self) -> str:
        explicit = self.llm_provider.strip().lower()
        if explicit in ("none", "off", "false", "disabled"):
            return "none"
        if explicit == "gemini":
            return "gemini" if self.gemini_api_key else "none"
        if explicit == "openai":
            return "openai" if self.openai_api_key else "none"
        if self.gemini_api_key:
            return "gemini"
        if self.openai_api_key:
            return "openai"
        return "none"


def load_config(config_path: str | Path = "channels.json", env_path: str | Path = ".env") -> RuntimeConfig:
    """Load channels.json and environment variables into a RuntimeConfig."""
    load_dotenv(env_path)
    cfg_path = Path(config_path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Channel config not found: {cfg_path}")

    raw: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
    settings = raw.get("settings") or {}
    raw_channels = raw.get("channels")
    if not isinstance(raw_channels, list):
        raise ValueError("channels.json must contain a 'channels' list")

    channels: list[ChannelConfig] = []
    for idx, item in enumerate(raw_channels):
        if not isinstance(item, dict):
            raise ValueError(f"Channel entry #{idx + 1} must be an object")
        name = str(item.get("name") or "").strip()
        source = str(item.get("source") or item.get("url") or "").strip()
        channel_id = str(item.get("channel_id") or "").strip()
        if not name:
            raise ValueError(f"Channel entry #{idx + 1} is missing 'name'")
        if not source and not channel_id:
            raise ValueError(f"Channel '{name}' must specify either 'source' or 'channel_id'")

        raw_dests = item.get("destinations")
        if raw_dests is None:
            dests = ["discord", "telegram"]
        elif isinstance(raw_dests, list):
            dests = [str(d).strip().lower() for d in raw_dests if str(d).strip()]
        else:
            raise ValueError(f"Channel '{name}' field 'destinations' must be a list")

        invalid_dests = [d for d in dests if d not in ("discord", "telegram")]
        if invalid_dests:
            raise ValueError(
                f"Channel '{name}' has unsupported destinations: {', '.join(invalid_dests)}"
            )

        ai_override = item.get("ai_captions")
        if ai_override is not None:
            ai_override = bool(ai_override)

        channels.append(
            ChannelConfig(
                name=name,
                source=source or f"https://www.youtube.com/channel/{channel_id}",
                channel_id=channel_id,
                category=str(item.get("category") or "Release").strip(),
                color=str(item.get("color") or "").strip(),
                enabled=bool(item.get("enabled", True)),
                destinations=dests,
                discord_webhook_env=str(item.get("discord_webhook_env") or "").strip(),
                discord_mention=str(item.get("discord_mention") or "").strip(),
                telegram_chat_id=str(item.get("telegram_chat_id") or "").strip(),
                telegram_chat_id_env=str(item.get("telegram_chat_id_env") or "").strip(),
                ai_captions=ai_override,
                notes=str(item.get("notes") or "").strip(),
            )
        )

    return RuntimeConfig(
        studio_name=str(raw.get("studio_name") or "Moon Studio").strip(),
        studio_tagline=str(raw.get("studio_tagline") or "AI Film & Music Releases").strip(),
        channels=channels,
        max_posts_per_channel=max(
            1, _env_int("MAX_POSTS_PER_CHANNEL", int(settings.get("max_posts_per_channel", 3)))
        ),
        seed_on_first_run=_env_bool(
            "SEED_ON_FIRST_RUN", bool(settings.get("seed_on_first_run", True))
        ),
        enable_shorts_detection=_env_bool(
            "ENABLE_SHORTS_DETECTION", bool(settings.get("enable_shorts_detection", True))
        ),
        ai_captions=_env_bool("AI_CAPTIONS", bool(settings.get("ai_captions", True))),
        dry_run=_env_bool("DRY_RUN", False),
        discord_webhook_url=os.environ.get("DISCORD_WEBHOOK_URL", "").strip(),
        discord_mention=os.environ.get("DISCORD_MENTION", "").strip(),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        llm_provider=os.environ.get("LLM_PROVIDER", "").strip(),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
        or "gemini-2.5-flash",
        openai_api_key=os.environ.get("OPENAI_API_KEY", "").strip(),
        openai_model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
        state_path=Path(os.environ.get("STATE_PATH", "data/state.json")),
        status_dir=Path(os.environ.get("STATUS_DIR", "docs")),
        config_path=cfg_path,
    )
