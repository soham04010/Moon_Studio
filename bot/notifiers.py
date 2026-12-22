"""Discord webhook and Telegram Bot API notification senders."""

from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from .youtube import VideoEntry

TYPE_COLORS = {
    "video": "#8b5cf6",     # Studio violet
    "short": "#ec4899",     # Magenta accent
    "premiere": "#f59e0b",  # Cinema amber
    "live": "#ef4444",      # On-air red
}

TYPE_BADGES = {
    "video": "NEW RELEASE",
    "short": "SHORT",
    "premiere": "PREMIERE",
    "live": "LIVE NOW",
}

TYPE_ICONS = {
    "video": "🎬",
    "short": "⚡",
    "premiere": "🍿",
    "live": "🔴",
}

HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def hex_to_int(hex_color: str, fallback: str = "#8b5cf6") -> int:
    match = HEX_COLOR_RE.match((hex_color or "").strip())
    if not match:
        match = HEX_COLOR_RE.match(fallback)
    return int(match.group(1), 16) if match else 0x8B5CF6


def resolve_accent_hex(entry: VideoEntry) -> str:
    if entry.color and HEX_COLOR_RE.match(entry.color.strip()):
        return "#" + entry.color.strip().lstrip("#").lower()
    return TYPE_COLORS.get(entry.release_type, "#8b5cf6")


def build_discord_payload(
    entry: VideoEntry,
    caption: str,
    studio_name: str,
    mention: str = "",
) -> dict[str, Any]:
    """Construct a rich Discord webhook payload for a YouTube release."""
    badge = TYPE_BADGES.get(entry.release_type, "NEW RELEASE")
    icon = TYPE_ICONS.get(entry.release_type, "🎬")
    accent_hex = resolve_accent_hex(entry)

    fields = [
        {"name": "Format", "value": f"{icon} {entry.release_type_label}", "inline": True},
        {"name": "Category", "value": entry.category or "Release", "inline": True},
    ]
    if entry.duration_formatted:
        fields.append({"name": "Duration", "value": entry.duration_formatted, "inline": True})

    embed: dict[str, Any] = {
        "author": {
            "name": f"{entry.channel_name}  •  {badge}",
            "url": f"https://www.youtube.com/channel/{entry.channel_id}",
        },
        "title": entry.title[:256],
        "url": entry.watch_url,
        "description": (caption or "Out now on YouTube.")[:4000],
        "color": hex_to_int(accent_hex),
        "fields": fields,
        "image": {"url": entry.best_thumbnail},
        "footer": {"text": f"{studio_name} • Release Bot"},
    }
    if entry.published_at:
        embed["timestamp"] = entry.published_at

    payload: dict[str, Any] = {
        "username": f"{studio_name} Releases"[:80],
        "embeds": [embed],
    }
    if mention.strip():
        payload["content"] = mention.strip()
        payload["allowed_mentions"] = {"parse": ["everyone", "roles"]}
    else:
        payload["allowed_mentions"] = {"parse": []}
    return payload


def build_telegram_text(entry: VideoEntry, caption: str, studio_name: str, max_len: int = 1000) -> str:
    """Build an HTML-safe Telegram message caption."""
    icon = TYPE_ICONS.get(entry.release_type, "🎬")
    badge = TYPE_BADGES.get(entry.release_type, "NEW RELEASE")

    meta_parts = [html.escape(entry.channel_name)]
    if entry.category:
        meta_parts.append(html.escape(entry.category))
    if entry.duration_formatted:
        meta_parts.append(html.escape(entry.duration_formatted))
    meta_line = " • ".join(meta_parts)

    header = (
        f"{icon} <b>{badge}</b> — {html.escape(studio_name)}\n\n"
        f"<b>{html.escape(entry.title)}</b>\n"
        f"<i>{meta_line}</i>\n\n"
    )
    footer = f'\n\n<a href="{html.escape(entry.watch_url, quote=True)}">Watch on YouTube →</a>'

    remaining = max(60, max_len - len(header) - len(footer))
    safe_caption = html.escape(caption or "Out now on YouTube.")
    if len(safe_caption) > remaining:
        safe_caption = safe_caption[: remaining - 1].rsplit(" ", 1)[0] + "…"
    return f"{header}{safe_caption}{footer}"


def build_telegram_markup(entry: VideoEntry) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "▶ Watch on YouTube", "url": entry.watch_url},
                {
                    "text": "Channel",
                    "url": f"https://www.youtube.com/channel/{entry.channel_id}",
                },
            ]
        ]
    }


def _redact_secret(message: str, secret: str) -> str:
    if not secret:
        return message
    return message.replace(secret, "[REDACTED]")


def _post_json_with_retry(
    url: str,
    payload: dict[str, Any],
    timeout: int = 15,
    retries: int = 2,
    secret_to_redact: str = "",
) -> tuple[int, str]:
    body = json.dumps(payload).encode("utf-8")
    last_error = ""
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": "StudioReleaseBot/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_body = resp.read().decode("utf-8", errors="replace")
                return resp.status, resp_body
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            last_error = _redact_secret(f"HTTP {exc.code}: {err_body[:240]}", secret_to_redact)
            if exc.code == 429 and attempt < retries:
                retry_after = 2.0
                header_val = exc.headers.get("Retry-After")
                if header_val:
                    try:
                        retry_after = min(15.0, float(header_val))
                    except ValueError:
                        pass
                else:
                    try:
                        parsed = json.loads(err_body)
                        retry_after = min(
                            15.0,
                            float(parsed.get("retry_after") or parsed.get("parameters", {}).get("retry_after") or 2.0),
                        )
                    except (ValueError, TypeError, json.JSONDecodeError):
                        pass
                time.sleep(retry_after)
                continue
            if exc.code in (500, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise RuntimeError(last_error) from None
        except urllib.error.URLError as exc:
            last_error = _redact_secret(str(exc), secret_to_redact)
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise RuntimeError(f"Network error: {last_error}") from None
    raise RuntimeError(last_error or "Unknown delivery error")


def send_discord(
    webhook_url: str,
    entry: VideoEntry,
    caption: str,
    studio_name: str,
    mention: str = "",
    timeout: int = 15,
) -> dict[str, Any]:
    """Post a rich embed message to a Discord webhook."""
    if not webhook_url:
        raise ValueError("Missing Discord webhook URL")
    payload = build_discord_payload(entry, caption, studio_name, mention=mention)
    status, _ = _post_json_with_retry(
        webhook_url, payload, timeout=timeout, secret_to_redact=webhook_url
    )
    return {"ok": True, "status": status}


def send_telegram(
    bot_token: str,
    chat_id: str,
    entry: VideoEntry,
    caption: str,
    studio_name: str,
    timeout: int = 15,
) -> dict[str, Any]:
    """Post a thumbnail photo card (with text fallback) to a Telegram chat/channel."""
    if not bot_token or not chat_id:
        raise ValueError("Missing Telegram bot token or chat ID")

    markup = build_telegram_markup(entry)
    base_url = f"https://api.telegram.org/bot{bot_token}"
    photo_payload = {
        "chat_id": chat_id,
        "photo": entry.best_thumbnail,
        "caption": build_telegram_text(entry, caption, studio_name, max_len=980),
        "parse_mode": "HTML",
        "reply_markup": markup,
    }
    try:
        status, _ = _post_json_with_retry(
            f"{base_url}/sendPhoto",
            photo_payload,
            timeout=timeout,
            retries=1,
            secret_to_redact=bot_token,
        )
        return {"ok": True, "status": status, "method": "sendPhoto"}
    except RuntimeError:
        # Fallback to plain text message with link preview if thumbnail fetch fails.
        msg_payload = {
            "chat_id": chat_id,
            "text": build_telegram_text(entry, caption, studio_name, max_len=3800),
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
            "reply_markup": markup,
        }
        status, _ = _post_json_with_retry(
            f"{base_url}/sendMessage",
            msg_payload,
            timeout=timeout,
            secret_to_redact=bot_token,
        )
        return {"ok": True, "status": status, "method": "sendMessage"}
