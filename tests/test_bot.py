"""Unit tests for the YouTube Release Bot (stdlib only, zero network calls)."""

from __future__ import annotations

import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bot import main as bot_main
from bot.captions import clean_description
from bot.config import ChannelConfig, RuntimeConfig
from bot.notifiers import build_discord_payload, build_telegram_markup, build_telegram_text
from bot.state import load_state
from bot.youtube import VideoEntry, extract_channel_id, parse_feed, parse_iso_duration

SAMPLE_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId>
  <title>Moon Studio</title>
  <author><name>Moon Studio</name></author>
  <entry>
    <yt:videoId>SHORT_001</yt:videoId>
    <yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId>
    <title>Neon Drift &amp; Glass #Shorts</title>
    <link rel="alternate" href="https://www.youtube.com/shorts/SHORT_001"/>
    <published>2026-12-20T18:00:00+00:00</published>
    <updated>2026-12-20T18:05:00+00:00</updated>
    <author><name>Moon Studio</name></author>
    <media:group>
      <media:description>Late night teaser cut. https://moon.studio
#shorts #film #ai #music #cinema</media:description>
      <media:thumbnail url="https://i.ytimg.com/vi/SHORT_001/hqdefault.jpg" width="480" height="360"/>
      <media:community>
        <media:statistics views="1240"/>
      </media:community>
    </media:group>
  </entry>
  <entry>
    <yt:videoId>VID_002</yt:videoId>
    <yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId>
    <title>Midnight Orbit (Official Short Film)</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=VID_002"/>
    <published>2026-12-18T12:00:00+00:00</published>
    <updated>2026-12-18T12:10:00+00:00</updated>
    <author><name>Moon Studio</name></author>
    <media:group>
      <media:description>A quiet sci-fi fable scored with analog synths.
Watch the behind the scenes at https://example.com/bts</media:description>
      <media:thumbnail url="https://i.ytimg.com/vi/VID_002/hqdefault.jpg" width="480" height="360"/>
    </media:group>
  </entry>
</feed>
"""


def _make_config(tmpdir: Path, discord: str = "https://discord.example/hook", tg_token: str = "tok", tg_chat: str = "@chan") -> RuntimeConfig:
    cfg_path = tmpdir / "channels.json"
    cfg_path.write_text(
        json.dumps(
            {
                "studio_name": "Moon Studio",
                "studio_tagline": "AI Film & Music",
                "settings": {"seed_on_first_run": True, "max_posts_per_channel": 3},
                "channels": [
                    {
                        "name": "Moon Studio",
                        "channel_id": "UC_x5XG1OV2P6uZZ5FSM9Ttw",
                        "category": "Short Film",
                        "color": "#f59e0b",
                        "enabled": True,
                        "destinations": ["discord", "telegram"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return RuntimeConfig(
        studio_name="Moon Studio",
        studio_tagline="AI Film & Music",
        channels=[
            ChannelConfig(
                name="Moon Studio",
                source="https://www.youtube.com/channel/UC_x5XG1OV2P6uZZ5FSM9Ttw",
                channel_id="UC_x5XG1OV2P6uZZ5FSM9Ttw",
                category="Short Film",
                color="#f59e0b",
                enabled=True,
                destinations=["discord", "telegram"],
            )
        ],
        max_posts_per_channel=3,
        seed_on_first_run=True,
        enable_shorts_detection=False,
        ai_captions=False,
        dry_run=False,
        discord_webhook_url=discord,
        discord_mention="",
        telegram_bot_token=tg_token,
        telegram_chat_id=tg_chat,
        llm_provider="none",
        gemini_api_key="",
        gemini_model="gemini-2.5-flash",
        openai_api_key="",
        openai_model="gpt-4o-mini",
        state_path=tmpdir / "state.json",
        status_dir=tmpdir / "docs",
        config_path=cfg_path,
    )


class TestYouTubeHelpers(unittest.TestCase):
    def test_extract_channel_id(self):
        self.assertEqual(
            extract_channel_id("UC_x5XG1OV2P6uZZ5FSM9Ttw"), "UC_x5XG1OV2P6uZZ5FSM9Ttw"
        )
        self.assertEqual(
            extract_channel_id("https://www.youtube.com/channel/UC_x5XG1OV2P6uZZ5FSM9Ttw/videos"),
            "UC_x5XG1OV2P6uZZ5FSM9Ttw",
        )
        self.assertEqual(extract_channel_id("https://www.youtube.com/@BlenderStudio"), "")

    def test_parse_iso_duration(self):
        self.assertEqual(parse_iso_duration("PT3M42S"), 222)
        self.assertEqual(parse_iso_duration("PT1H02M05S"), 3725)
        self.assertIsNone(parse_iso_duration("invalid"))

    def test_parse_feed(self):
        entries = parse_feed(SAMPLE_FEED, category="Short Film", color="#f59e0b")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].video_id, "SHORT_001")
        self.assertEqual(entries[0].title, "Neon Drift & Glass #Shorts")
        self.assertEqual(entries[0].release_type, "short")
        self.assertEqual(entries[0].views, 1240)
        self.assertEqual(entries[1].video_id, "VID_002")
        self.assertEqual(entries[1].release_type, "video")

    def test_clean_description_strips_links_and_hashtag_spam(self):
        raw = "First line https://moon.studio/drop\n#a #b #c #d #e\nSecond line."
        cleaned = clean_description(raw, max_chars=120)
        self.assertNotIn("https://", cleaned)
        self.assertNotIn("#a", cleaned)
        self.assertIn("First line", cleaned)
        self.assertIn("Second line.", cleaned)


class TestNotifiers(unittest.TestCase):
    def setUp(self):
        self.entry = VideoEntry(
            video_id="VID_002",
            title="Midnight <Orbit> & Echoes",
            url="https://www.youtube.com/watch?v=VID_002",
            channel_id="UC_x5XG1OV2P6uZZ5FSM9Ttw",
            channel_name="Moon Studio",
            published_at="2026-12-18T12:00:00Z",
            release_type="premiere",
            duration_seconds=222,
            category="Short Film",
            color="#f59e0b",
        )

    def test_discord_payload(self):
        payload = build_discord_payload(self.entry, "New sci-fi short out now.", "Moon Studio", "@here")
        self.assertEqual(payload["content"], "@here")
        embed = payload["embeds"][0]
        self.assertEqual(embed["color"], 0xF59E0B)
        self.assertIn("PREMIERE", embed["author"]["name"])
        self.assertEqual(embed["fields"][2]["value"], "3:42")
        self.assertEqual(embed["image"]["url"], self.entry.best_thumbnail)

    def test_telegram_html_escaping(self):
        text = build_telegram_text(self.entry, "Watch <this> & enjoy.", "Moon Studio")
        self.assertIn("Midnight &lt;Orbit&gt; &amp; Echoes", text)
        self.assertIn("Watch &lt;this&gt; &amp; enjoy.", text)
        markup = build_telegram_markup(self.entry)
        self.assertEqual(markup["inline_keyboard"][0][0]["url"], self.entry.watch_url)


class TestOrchestration(unittest.TestCase):
    def _args(self, **overrides):
        base = {
            "config": "channels.json",
            "env": ".env",
            "dry_run": False,
            "update_state": False,
            "write_status": False,
            "send_latest": False,
            "seed_only": False,
            "resolve_handles": False,
            "save_ids": False,
            "skip_enrich": True,
            "validate_config": False,
            "channel": "",
        }
        base.update(overrides)
        return argparse.Namespace(**base)

    def test_first_run_seeds_then_partial_failure_retries_only_failed_dest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            cfg = _make_config(tmpdir)

            with (
                mock.patch("bot.main.load_config", return_value=cfg),
                mock.patch("bot.main.fetch_feed", return_value=SAMPLE_FEED),
                mock.patch("bot.main.send_discord") as m_discord,
                mock.patch("bot.main.send_telegram") as m_tg,
            ):
                # Run 1: First run should seed existing items without posting.
                rc = bot_main.run(self._args())
                self.assertEqual(rc, 0)
                m_discord.assert_not_called()
                m_tg.assert_not_called()
                state = load_state(cfg.state_path)
                self.assertTrue(state["channels"]["UC_x5XG1OV2P6uZZ5FSM9Ttw"]["initialized"])

            # Feed with 1 new upload
            new_feed = SAMPLE_FEED.replace(
                "<entry>",
                """<entry>
    <yt:videoId>NEW_003</yt:videoId>
    <yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId>
    <title>Solaris Theme (Live)</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=NEW_003"/>
    <published>2026-12-22T09:00:00+00:00</published>
    <author><name>Moon Studio</name></author>
    <media:group>
      <media:description>Fresh analog cue from the studio.</media:description>
    </media:group>
  </entry>
  <entry>""",
                1,
            )

            with (
                mock.patch("bot.main.load_config", return_value=cfg),
                mock.patch("bot.main.fetch_feed", return_value=new_feed),
                mock.patch("bot.main.send_discord") as m_discord,
                mock.patch("bot.main.send_telegram", side_effect=RuntimeError("timeout")) as m_tg,
            ):
                # Run 2: Discord succeeds, Telegram fails -> NOT marked seen yet.
                bot_main.run(self._args())
                self.assertEqual(m_discord.call_count, 1)
                self.assertEqual(m_tg.call_count, 1)
                state = load_state(cfg.state_path)
                self.assertNotIn("NEW_003", state["channels"]["UC_x5XG1OV2P6uZZ5FSM9Ttw"]["seen_video_ids"])

            with (
                mock.patch("bot.main.load_config", return_value=cfg),
                mock.patch("bot.main.fetch_feed", return_value=new_feed),
                mock.patch("bot.main.send_discord") as m_discord,
                mock.patch("bot.main.send_telegram") as m_tg,
            ):
                # Run 3: Retries ONLY Telegram (no Discord double-post!), then marks seen.
                rc = bot_main.run(self._args())
                self.assertEqual(rc, 0)
                m_discord.assert_not_called()
                self.assertEqual(m_tg.call_count, 1)
                state = load_state(cfg.state_path)
                self.assertIn("NEW_003", state["channels"]["UC_x5XG1OV2P6uZZ5FSM9Ttw"]["seen_video_ids"])

    def test_dry_run_does_not_create_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            cfg = _make_config(tmpdir, discord="", tg_token="", tg_chat="")
            with (
                mock.patch("bot.main.load_config", return_value=cfg),
                mock.patch("bot.main.fetch_feed", return_value=SAMPLE_FEED),
            ):
                rc = bot_main.run(self._args(dry_run=True, write_status=True))
                self.assertEqual(rc, 0)
                self.assertFalse(cfg.state_path.exists())
                self.assertTrue((cfg.status_dir / "status.json").is_file())
                self.assertTrue((cfg.status_dir / "status-data.js").is_file())


if __name__ == "__main__":
    unittest.main()
