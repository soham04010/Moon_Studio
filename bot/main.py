"""CLI entrypoint for the YouTube -> Discord/Telegram Release Bot."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

from .captions import generate_caption
from .config import ChannelConfig, RuntimeConfig, load_config
from .notifiers import (
    build_discord_payload,
    build_telegram_text,
    resolve_accent_hex,
    send_discord,
    send_telegram,
)
from .state import (
    export_public_status,
    find_post,
    get_channel_state,
    load_state,
    save_state,
    upsert_post,
    utc_now_iso,
)
from .youtube import (
    VideoEntry,
    enrich_video_entry,
    extract_channel_id,
    fetch_feed,
    parse_feed,
    resolve_channel_id,
)


def _save_resolved_ids(config_path: Path, resolved_map: dict[str, str]) -> bool:
    """Persist resolved UC... channel IDs back into channels.json."""
    if not resolved_map:
        return False
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    changed = False
    for item in raw.get("channels", []):
        name = str(item.get("name") or "").strip()
        if name in resolved_map and not extract_channel_id(str(item.get("channel_id") or "")):
            item["channel_id"] = resolved_map[name]
            changed = True
    if changed:
        config_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return changed


def _target_destinations(channel: ChannelConfig, config: RuntimeConfig) -> list[str]:
    targets: list[str] = []
    if "discord" in channel.destinations and channel.resolved_discord_webhook(
        config.discord_webhook_url
    ):
        targets.append("discord")
    if (
        "telegram" in channel.destinations
        and config.telegram_bot_token
        and channel.resolved_telegram_chat_id(config.telegram_chat_id)
    ):
        targets.append("telegram")
    return targets


def _print_dry_run_preview(
    entry: VideoEntry,
    caption: str,
    caption_source: str,
    config: RuntimeConfig,
    mention: str,
    targets: list[str],
) -> None:
    print(f"\n  [DRY] Would announce: {entry.title}")
    print(f"        Type: {entry.release_type_label} | Duration: {entry.duration_formatted or 'n/a'} | Caption: {caption_source}")
    print(f"        URL:  {entry.watch_url}")
    print(f"        Thumb:{entry.best_thumbnail}")
    print(f"        Targets: {', '.join(targets) if targets else 'none configured (preview only)'}")
    discord_payload = build_discord_payload(entry, caption, config.studio_name, mention=mention)
    embed = discord_payload["embeds"][0]
    print(f"        Discord embed: [{embed['author']['name']}] {embed['description']}")
    tg_text = build_telegram_text(entry, caption, config.studio_name)
    preview_line = tg_text.replace("\n", " | ")
    if len(preview_line) > 180:
        preview_line = preview_line[:177] + "..."
    print(f"        Telegram card: {preview_line}")


def _process_video(
    entry: VideoEntry,
    channel: ChannelConfig,
    config: RuntimeConfig,
    state: dict[str, Any],
    dry_run: bool,
    force_send: bool,
    skip_enrich: bool,
) -> tuple[bool, bool, dict[str, str]]:
    """Process one candidate video.

    Returns (all_succeeded, posted_any, deliveries_map).
    """
    if not skip_enrich:
        enrich_video_entry(entry, check_shorts=config.enable_shorts_detection)

    existing = find_post(state, entry.video_id)
    prev_deliveries: dict[str, str] = dict((existing or {}).get("deliveries") or {})

    targets = _target_destinations(channel, config)
    mention = channel.discord_mention or config.discord_mention
    caption, caption_source = generate_caption(entry, config, channel.ai_captions)

    if dry_run:
        _print_dry_run_preview(entry, caption, caption_source, config, mention, targets)
        preview_deliveries = {d: "preview" for d in (targets or channel.destinations)}
        record = {
            "video_id": entry.video_id,
            "channel_id": entry.channel_id,
            "channel_name": entry.channel_name,
            "title": entry.title,
            "url": entry.watch_url,
            "thumbnail_url": entry.best_thumbnail,
            "published_at": entry.published_at,
            "posted_at": utc_now_iso(),
            "release_type": entry.release_type,
            "release_type_label": entry.release_type_label,
            "duration_formatted": entry.duration_formatted,
            "category": entry.category,
            "color": resolve_accent_hex(entry),
            "caption": caption,
            "caption_source": caption_source,
            "deliveries": preview_deliveries,
        }
        upsert_post(state, record)
        return True, False, preview_deliveries

    if not targets:
        print(
            f"  [WARN] No webhook/token configured for '{channel.name}'. "
            "Set DISCORD_WEBHOOK_URL and/or TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID."
        )
        return False, False, prev_deliveries

    deliveries = dict(prev_deliveries)
    posted_any = False
    all_ok = True

    for dest in targets:
        if not force_send and prev_deliveries.get(dest) == "sent":
            print(f"  [SKIP] Already sent '{entry.video_id}' to {dest}.")
            continue
        try:
            if dest == "discord":
                webhook = channel.resolved_discord_webhook(config.discord_webhook_url)
                send_discord(webhook, entry, caption, config.studio_name, mention=mention)
            elif dest == "telegram":
                chat_id = channel.resolved_telegram_chat_id(config.telegram_chat_id)
                send_telegram(config.telegram_bot_token, chat_id, entry, caption, config.studio_name)
            deliveries[dest] = "sent"
            posted_any = True
            print(f"  [OK] Sent '{entry.title}' -> {dest}")
        except Exception as exc:
            deliveries[dest] = "failed"
            all_ok = False
            print(f"  [ERR] Failed sending '{entry.title}' -> {dest}: {exc}")

    record = {
        "video_id": entry.video_id,
        "channel_id": entry.channel_id,
        "channel_name": entry.channel_name,
        "title": entry.title,
        "url": entry.watch_url,
        "thumbnail_url": entry.best_thumbnail,
        "published_at": entry.published_at,
        "posted_at": utc_now_iso(),
        "release_type": entry.release_type,
        "release_type_label": entry.release_type_label,
        "duration_formatted": entry.duration_formatted,
        "category": entry.category,
        "color": resolve_accent_hex(entry),
        "caption": caption,
        "caption_source": caption_source,
        "deliveries": deliveries,
    }
    upsert_post(state, record)
    return all_ok, posted_any, deliveries


def run(args: argparse.Namespace) -> int:
    config = load_config(args.config, args.env)
    if args.validate_config:
        print(
            f"[OK] Valid config: {config.studio_name} | "
            f"{len(config.channels)} channel(s) | "
            f"active destinations: {', '.join(config.active_destinations) or 'none'} | "
            f"LLM: {config.effective_llm_provider}"
        )
        return 0

    dry_run = bool(args.dry_run or config.dry_run)
    prod_state = load_state(config.state_path)
    # In dry-run mode we work on an isolated copy unless --update-state is set.
    working_state = prod_state if (not dry_run or args.update_state) else copy.deepcopy(prod_state)

    enabled_channels = [ch for ch in config.channels if ch.enabled]
    if args.channel:
        needle = args.channel.strip().lower()
        enabled_channels = [
            ch
            for ch in enabled_channels
            if needle in ch.name.lower() or needle == ch.channel_id.lower()
        ]
        if not enabled_channels:
            print(f"[ERR] No enabled channel matched filter {args.channel!r}")
            return 1

    print(
        f"[INFO] {config.studio_name} Release Bot | mode={'DRY-RUN' if dry_run else 'LIVE'} | "
        f"channels={len(enabled_channels)} | destinations={','.join(config.active_destinations) or 'none'} | "
        f"ai={config.effective_llm_provider}"
    )

    resolved_for_save: dict[str, str] = {}
    errors = 0
    total_posted = 0
    now_iso = utc_now_iso()

    for channel in enabled_channels:
        print(f"\n[INFO] Checking '{channel.name}' ({channel.source})")
        try:
            cid = extract_channel_id(channel.channel_id) or extract_channel_id(channel.source)
            if not cid:
                cid = resolve_channel_id(channel.source)
                print(f"  [OK] Resolved channel ID: {cid}")
            if not extract_channel_id(channel.channel_id):
                resolved_for_save[channel.name] = cid
            channel.channel_id = cid

            if args.resolve_handles:
                continue

            xml_text = fetch_feed(cid)
            entries = parse_feed(
                xml_text,
                fallback_channel_name=channel.name,
                category=channel.category,
                color=channel.color,
            )
        except Exception as exc:
            errors += 1
            print(f"  [ERR] Feed error for '{channel.name}': {exc}")
            if channel.channel_id:
                ch_state = get_channel_state(working_state, channel.channel_id)
                ch_state["last_checked_at"] = now_iso
                ch_state["last_error"] = str(exc)[:240]
            continue

        ch_state = get_channel_state(working_state, channel.channel_id)
        ch_state["name"] = channel.name
        ch_state["channel_id"] = channel.channel_id
        ch_state["source"] = channel.source
        ch_state["category"] = channel.category
        ch_state["color"] = channel.color
        ch_state["enabled"] = channel.enabled
        ch_state["last_checked_at"] = now_iso
        ch_state["last_error"] = ""

        if not entries:
            print("  [INFO] Feed returned 0 videos.")
            ch_state["initialized"] = True
            continue

        seen_ids: list[str] = ch_state.setdefault("seen_video_ids", [])
        seen_set = set(seen_ids)

        if args.seed_only:
            added = 0
            for e in reversed(entries):
                if e.video_id not in seen_set:
                    seen_ids.append(e.video_id)
                    seen_set.add(e.video_id)
                    added += 1
            ch_state["initialized"] = True
            print(f"  [SEED] Marked {added} existing video(s) as seen.")
            continue

        if args.send_latest:
            target = entries[0]
            print(f"  [INFO] --send-latest selected: {target.title}")
            all_ok, posted_any, _ = _process_video(
                target,
                channel,
                config,
                working_state,
                dry_run=dry_run,
                force_send=True,
                skip_enrich=args.skip_enrich,
            )
            if posted_any:
                total_posted += 1
            if not all_ok:
                errors += 1
            # Seed the rest so future runs only post truly new uploads.
            for e in reversed(entries):
                if e.video_id == target.video_id and not all_ok:
                    continue
                if e.video_id not in seen_set:
                    seen_ids.append(e.video_id)
                    seen_set.add(e.video_id)
            ch_state["initialized"] = True
            continue

        # First-run safety: avoid flooding Discord/Telegram with 15 old videos.
        if not ch_state.get("initialized") and config.seed_on_first_run and not dry_run:
            for e in reversed(entries):
                if e.video_id not in seen_set:
                    seen_ids.append(e.video_id)
                    seen_set.add(e.video_id)
            ch_state["initialized"] = True
            print(
                f"  [SEED] First run for '{channel.name}': baseline seeded with "
                f"{len(entries)} video(s). Future uploads will be posted automatically."
            )
            continue

        unseen = [e for e in entries if e.video_id not in seen_set]
        if not unseen:
            print("  [INFO] No new uploads.")
            ch_state["initialized"] = True
            continue

        # Post oldest -> newest, capped at max_posts_per_channel.
        to_process = list(reversed(unseen[: config.max_posts_per_channel]))
        if dry_run and not ch_state.get("initialized"):
            to_process = list(reversed(entries[: min(2, config.max_posts_per_channel)]))
            print(f"  [INFO] First-run dry-run previewing latest {len(to_process)} upload(s).")

        for entry in to_process:
            all_ok, posted_any, _ = _process_video(
                entry,
                channel,
                config,
                working_state,
                dry_run=dry_run,
                force_send=False,
                skip_enrich=args.skip_enrich,
            )
            if posted_any:
                total_posted += 1
            if all_ok:
                if entry.video_id not in seen_set:
                    seen_ids.append(entry.video_id)
                    seen_set.add(entry.video_id)
            else:
                errors += 1

        # Mark older backlog items as seen so we don't keep slowly draining old uploads.
        if len(unseen) > config.max_posts_per_channel:
            for backlog in unseen[config.max_posts_per_channel :]:
                if backlog.video_id not in seen_set:
                    seen_ids.append(backlog.video_id)
                    seen_set.add(backlog.video_id)
        ch_state["initialized"] = True

    if args.save_ids and resolved_for_save:
        if _save_resolved_ids(config.config_path, resolved_for_save):
            print(f"\n[OK] Saved {len(resolved_for_save)} resolved channel ID(s) to {config.config_path}")

    if args.resolve_handles:
        return 1 if errors else 0

    working_state["last_run_at"] = now_iso
    working_state["last_run_mode"] = "dry-run" if dry_run else "live"

    if not dry_run or args.update_state:
        save_state(config.state_path, working_state)
        status_path = export_public_status(working_state, config)
        print(f"\n[OK] State saved -> {config.state_path} | Status exported -> {status_path}")
    elif args.write_status:
        status_path = export_public_status(working_state, config)
        print(f"\n[OK] Dry-run preview snapshot exported -> {status_path}")

    print(f"[INFO] Done. Posted={total_posted}, Errors={errors}")
    # Only fail the workflow if every single check broke; partial transient errors are logged cleanly.
    return 1 if errors and errors >= len(enabled_channels) else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Monitor YouTube channels and post new releases to Discord & Telegram."
    )
    parser.add_argument("--config", default="channels.json", help="Path to channels.json")
    parser.add_argument("--env", default=".env", help="Path to optional .env file")
    parser.add_argument("--dry-run", action="store_true", help="Preview messages without sending")
    parser.add_argument(
        "--update-state",
        action="store_true",
        help="Allow --dry-run to write state.json (useful for initial seeding)",
    )
    parser.add_argument(
        "--write-status",
        action="store_true",
        help="Export docs/status.json and docs/status-data.js during --dry-run",
    )
    parser.add_argument(
        "--send-latest",
        action="store_true",
        help="Force posting the single latest upload per channel (great for demos/tests)",
    )
    parser.add_argument(
        "--seed-only",
        action="store_true",
        help="Record existing feed uploads as seen without posting",
    )
    parser.add_argument(
        "--resolve-handles",
        action="store_true",
        help="Resolve channel @handles/URLs to UC... IDs without fetching feeds",
    )
    parser.add_argument(
        "--save-ids",
        action="store_true",
        help="Write newly resolved UC... channel IDs back into channels.json",
    )
    parser.add_argument(
        "--skip-enrich",
        action="store_true",
        help="Skip watch-page duration/Shorts probe for faster runs",
    )
    parser.add_argument(
        "--validate-config",
        action="store_true",
        help="Validate channels.json and environment setup, then exit",
    )
    parser.add_argument(
        "--channel",
        default="",
        help="Only run for a single channel matching this name or channel ID",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:
        print(f"[ERR] Fatal: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
