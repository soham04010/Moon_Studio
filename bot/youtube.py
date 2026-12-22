"""YouTube RSS feed fetching, channel ID resolution, and release classification."""

from __future__ import annotations

import html
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

USER_AGENT = (
    "Mozilla/5.0 (compatible; StudioReleaseBot/1.0; +https://github.com/) "
    "AppleWebKit/537.36 (KHTML, like Gecko)"
)

CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
URL_CHANNEL_ID_RE = re.compile(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{22})")
HTML_CHANNEL_PATTERNS = [
    re.compile(r'<link[^>]+rel="canonical"[^>]+href="https://www\.youtube\.com/channel/(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'<meta[^>]+itemprop="identifier"[^>]+content="(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"externalId":"(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"channelId":"(UC[A-Za-z0-9_-]{22})"'),
]
ISO_DURATION_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")

ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}

RELEASE_TYPE_LABELS = {
    "video": "New Release",
    "short": "YouTube Short",
    "premiere": "Premiere",
    "live": "Live Stream",
}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass
class VideoEntry:
    """Normalized metadata for a YouTube upload from RSS + optional enrichment."""

    video_id: str
    title: str
    url: str
    channel_id: str
    channel_name: str
    published_at: str
    updated_at: str = ""
    description: str = ""
    thumbnail_url: str = ""
    release_type: str = "video"  # video | short | premiere | live
    duration_seconds: int | None = None
    views: int | None = None
    category: str = "Release"
    color: str = ""

    @property
    def release_type_label(self) -> str:
        return RELEASE_TYPE_LABELS.get(self.release_type, "New Release")

    @property
    def duration_formatted(self) -> str:
        if self.duration_seconds is None or self.duration_seconds <= 0:
            return ""
        total = int(self.duration_seconds)
        hours, rem = divmod(total, 3600)
        minutes, seconds = divmod(rem, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"

    @property
    def watch_url(self) -> str:
        if self.release_type == "short":
            return f"https://www.youtube.com/shorts/{self.video_id}"
        return f"https://www.youtube.com/watch?v={self.video_id}"

    @property
    def best_thumbnail(self) -> str:
        if self.thumbnail_url:
            return self.thumbnail_url
        return f"https://i.ytimg.com/vi/{self.video_id}/hqdefault.jpg"


def extract_channel_id(value: str) -> str:
    """Return a valid UC... channel ID directly from an ID or /channel/ URL, else ''."""
    cleaned = value.strip()
    if CHANNEL_ID_RE.match(cleaned):
        return cleaned
    match = URL_CHANNEL_ID_RE.search(cleaned)
    if match:
        return match.group(1)
    return ""


def _http_get_text(url: str, timeout: int = 15, retries: int = 2) -> str:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                charset = resp.headers.get_content_charset() or "utf-8"
                return resp.read().decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def resolve_channel_id(source: str, timeout: int = 15) -> str:
    """Resolve a YouTube channel ID, @handle, or URL into its canonical UC... ID."""
    direct = extract_channel_id(source)
    if direct:
        return direct

    url = source.strip()
    if url.startswith("@"):
        url = f"https://www.youtube.com/{url}"
    elif not url.startswith(("http://", "https://")):
        url = f"https://www.youtube.com/@{url.lstrip('/')}"

    page = _http_get_text(url, timeout=timeout)
    for pattern in HTML_CHANNEL_PATTERNS:
        match = pattern.search(page)
        if match:
            return match.group(1)
    raise ValueError(f"Could not resolve a YouTube channel ID from {source!r}")


def fetch_feed(channel_id: str, timeout: int = 15) -> str:
    """Download the public Atom RSS feed for a YouTube channel ID."""
    cid = extract_channel_id(channel_id)
    if not cid:
        raise ValueError(f"Invalid YouTube channel ID: {channel_id!r}")
    feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
    return _http_get_text(feed_url, timeout=timeout)


def parse_iso_duration(value: str) -> int | None:
    """Convert ISO-8601 duration like 'PT3M42S' to total seconds."""
    if not value:
        return None
    match = ISO_DURATION_RE.fullmatch(value.strip())
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    total = hours * 3600 + minutes * 60 + seconds
    return total if total > 0 else None


def parse_feed(
    xml_text: str,
    fallback_channel_name: str = "",
    category: str = "Release",
    color: str = "",
) -> list[VideoEntry]:
    """Parse a YouTube Atom XML feed into VideoEntry objects (newest first)."""
    root = ET.fromstring(xml_text)
    feed_channel_id = (root.findtext("yt:channelId", "", ATOM_NS) or "").strip()
    feed_author = (root.findtext("atom:author/atom:name", "", ATOM_NS) or "").strip()
    feed_title = (root.findtext("atom:title", "", ATOM_NS) or "").strip()
    default_channel_name = fallback_channel_name or feed_author or feed_title

    entries: list[VideoEntry] = []
    for node in root.findall("atom:entry", ATOM_NS):
        video_id = (node.findtext("yt:videoId", "", ATOM_NS) or "").strip()
        if not video_id:
            continue

        title = html.unescape((node.findtext("atom:title", "", ATOM_NS) or "Untitled").strip())
        published_at = (node.findtext("atom:published", "", ATOM_NS) or "").strip()
        updated_at = (node.findtext("atom:updated", "", ATOM_NS) or "").strip()
        entry_channel_id = (
            node.findtext("yt:channelId", "", ATOM_NS) or feed_channel_id
        ).strip()
        entry_author = (
            node.findtext("atom:author/atom:name", "", ATOM_NS) or default_channel_name
        ).strip()

        link_el = node.find("atom:link[@rel='alternate']", ATOM_NS)
        href = (link_el.attrib.get("href") if link_el is not None else "") or ""
        if not href:
            href = f"https://www.youtube.com/watch?v={video_id}"

        group = node.find("media:group", ATOM_NS)
        description = ""
        thumbnail_url = ""
        views: int | None = None
        if group is not None:
            raw_desc = group.findtext("media:description", "", ATOM_NS) or ""
            description = html.unescape(raw_desc).strip()
            thumb_el = group.find("media:thumbnail", ATOM_NS)
            if thumb_el is not None:
                thumbnail_url = (thumb_el.attrib.get("url") or "").strip()
            stats_el = group.find("media:community/media:statistics", ATOM_NS)
            if stats_el is not None and stats_el.attrib.get("views", "").isdigit():
                views = int(stats_el.attrib["views"])

        if not thumbnail_url:
            thumbnail_url = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

        initial_type = "short" if "/shorts/" in href else _detect_type_from_text(title, description)

        entries.append(
            VideoEntry(
                video_id=video_id,
                title=title,
                url=href,
                channel_id=entry_channel_id,
                channel_name=entry_author,
                published_at=published_at,
                updated_at=updated_at,
                description=description,
                thumbnail_url=thumbnail_url,
                release_type=initial_type,
                views=views,
                category=category,
                color=color,
            )
        )

    entries.sort(key=lambda e: e.published_at, reverse=True)
    return entries


def _detect_type_from_text(title: str, description: str) -> str:
    combined = f"{title}\n{description[:400]}".lower()
    if re.search(r"#shorts?\b", combined):
        return "short"
    if re.search(r"\b(premiere|premiering)\b", title.lower()) or "#premiere" in combined:
        return "premiere"
    if re.search(r"\b(livestream|live now|live stream)\b", title.lower()):
        return "live"
    return "video"


def is_youtube_short(video_id: str, timeout: int = 8) -> bool | None:
    """Check whether /shorts/{video_id} stays on /shorts (200) vs redirects (303)."""
    opener = urllib.request.build_opener(_NoRedirectHandler)
    req = urllib.request.Request(
        f"https://www.youtube.com/shorts/{video_id}",
        method="HEAD",
        headers={"User-Agent": USER_AGENT},
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            return False
        return None
    except urllib.error.URLError:
        return None


def enrich_video_entry(entry: VideoEntry, check_shorts: bool = True, timeout: int = 10) -> VideoEntry:
    """Best-effort metadata enrichment (duration, premiere/live, Shorts check, maxres thumb)."""
    if "/shorts/" in entry.url:
        entry.release_type = "short"

    try:
        watch_html = _http_get_text(
            f"https://www.youtube.com/watch?v={entry.video_id}", timeout=timeout, retries=1
        )
        dur_match = re.search(r'itemprop="duration"[^>]+content="(PT[^"]+)"', watch_html)
        if dur_match:
            entry.duration_seconds = parse_iso_duration(dur_match.group(1))
        else:
            sec_match = re.search(r'"lengthSeconds":"(\d+)"', watch_html)
            if sec_match:
                val = int(sec_match.group(1))
                entry.duration_seconds = val if val > 0 else None

        if '"isUpcoming":true' in watch_html:
            entry.release_type = "premiere"
        elif '"isLiveNow":true' in watch_html or '"isLiveBroadcast":true' in watch_html:
            if '"endTimestamp"' not in watch_html and '"isLiveNow":true' in watch_html:
                entry.release_type = "live"
    except Exception:
        pass

    if check_shorts and entry.release_type == "video":
        if entry.duration_seconds is None or entry.duration_seconds <= 185:
            short_flag = is_youtube_short(entry.video_id, timeout=min(timeout, 8))
            if short_flag is True:
                entry.release_type = "short"

    return entry
