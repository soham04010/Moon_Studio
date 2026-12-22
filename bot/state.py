"""Atomic state persistence and public status snapshot export."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import RuntimeConfig

MAX_SEEN_IDS = 250
MAX_POST_HISTORY = 50


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "last_run_at": "",
        "last_run_mode": "idle",
        "channels": {},
        "posts": [],
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return empty_state()
        data.setdefault("version", 1)
        data.setdefault("last_run_at", "")
        data.setdefault("last_run_mode", "idle")
        data.setdefault("channels", {})
        data.setdefault("posts", [])
        return data
    except (json.JSONDecodeError, OSError):
        return empty_state()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save_state(path: Path, state: dict[str, Any]) -> None:
    state["posts"] = list(state.get("posts", []))[:MAX_POST_HISTORY]
    channels = state.get("channels", {})
    for ch_state in channels.values():
        seen = ch_state.get("seen_video_ids", [])
        if len(seen) > MAX_SEEN_IDS:
            ch_state["seen_video_ids"] = seen[-MAX_SEEN_IDS:]
    _atomic_write_text(path, json.dumps(state, indent=2, ensure_ascii=False) + "\n")


def get_channel_state(state: dict[str, Any], channel_id: str) -> dict[str, Any]:
    channels = state.setdefault("channels", {})
    entry = channels.get(channel_id)
    if entry is None:
        entry = {
            "name": "",
            "channel_id": channel_id,
            "source": "",
            "category": "Release",
            "color": "",
            "enabled": True,
            "initialized": False,
            "last_checked_at": "",
            "last_error": "",
            "seen_video_ids": [],
        }
        channels[channel_id] = entry
    return entry


def find_post(state: dict[str, Any], video_id: str) -> dict[str, Any] | None:
    for item in state.get("posts", []):
        if item.get("video_id") == video_id:
            return item
    return None


def upsert_post(state: dict[str, Any], record: dict[str, Any]) -> None:
    posts = state.setdefault("posts", [])
    vid = record.get("video_id")
    for idx, existing in enumerate(posts):
        if existing.get("video_id") == vid:
            merged_deliveries = {
                **(existing.get("deliveries") or {}),
                **(record.get("deliveries") or {}),
            }
            updated = {**existing, **record, "deliveries": merged_deliveries}
            posts[idx] = updated
            return
    posts.insert(0, record)
    posts.sort(key=lambda p: p.get("published_at") or p.get("posted_at") or "", reverse=True)
    del posts[MAX_POST_HISTORY:]


def build_public_status(state: dict[str, Any], config: RuntimeConfig) -> dict[str, Any]:
    """Build a secret-free snapshot for the static GitHub Pages dashboard."""
    configured_channels = []
    state_channels = state.get("channels", {})
    for ch in config.channels:
        st = state_channels.get(ch.channel_id) or {}
        configured_channels.append(
            {
                "name": ch.name,
                "channel_id": ch.channel_id or st.get("channel_id", ""),
                "source": ch.source,
                "category": ch.category,
                "color": ch.color or "#8b5cf6",
                "enabled": ch.enabled,
                "destinations": ch.destinations,
                "notes": ch.notes,
                "initialized": bool(st.get("initialized", False)),
                "last_checked_at": st.get("last_checked_at", ""),
                "last_error": st.get("last_error", ""),
                "seen_count": len(st.get("seen_video_ids", [])),
            }
        )

    posts = state.get("posts", [])[:24]
    total_sent = sum(
        1
        for p in state.get("posts", [])
        if any(v == "sent" for v in (p.get("deliveries") or {}).values())
    )
    return {
        "studio_name": config.studio_name,
        "studio_tagline": config.studio_tagline,
        "generated_at": utc_now_iso(),
        "last_run_at": state.get("last_run_at", ""),
        "last_run_mode": state.get("last_run_mode", "idle"),
        "active_destinations": config.active_destinations,
        "llm_provider": config.effective_llm_provider,
        "stats": {
            "channels_tracked": sum(1 for c in config.channels if c.enabled),
            "channels_total": len(config.channels),
            "posts_logged": len(state.get("posts", [])),
            "posts_sent": total_sent,
        },
        "channels": configured_channels,
        "posts": posts,
    }


def export_public_status(state: dict[str, Any], config: RuntimeConfig) -> Path:
    """Write docs/status.json and docs/status-data.js (for file:// preview support)."""
    snapshot = build_public_status(state, config)
    status_dir = config.status_dir
    status_json_path = status_dir / "status.json"
    status_js_path = status_dir / "status-data.js"
    payload = json.dumps(snapshot, indent=2, ensure_ascii=False)
    _atomic_write_text(status_json_path, payload + "\n")
    _atomic_write_text(status_js_path, f"window.__STUDIO_STATUS__ = {payload};\n")
    return status_json_path
