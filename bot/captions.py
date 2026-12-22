"""Optional AI hype caption generator (Gemini or OpenAI) with zero dependencies."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from .config import RuntimeConfig
from .youtube import VideoEntry

URL_RE = re.compile(r"https?://\S+")
MULTISPACE_RE = re.compile(r"\s+")


def clean_description(text: str, max_chars: int = 240) -> str:
    """Create a tidy, URL-free fallback summary from a YouTube description."""
    if not text:
        return "Just dropped on YouTube — watch the new release now."
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        # Skip lines that are only links or hashtag spam
        if re.fullmatch(r"(https?://\S+\s*)+", line):
            continue
        if len(re.findall(r"#\w+", line)) >= 4 and len(line) < 120:
            continue
        cleaned = URL_RE.sub("", line)
        cleaned = MULTISPACE_RE.sub(" ", cleaned).strip(" -|•")
        if cleaned:
            lines.append(cleaned)
        if sum(len(x) for x in lines) >= max_chars:
            break
    summary = " ".join(lines).strip()
    if not summary:
        return "Just dropped on YouTube — watch the new release now."
    if len(summary) <= max_chars:
        return summary
    cut = summary[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return f"{cut}…"


def _build_prompt(entry: VideoEntry, studio_name: str) -> str:
    desc_excerpt = (entry.description or "").strip()[:800]
    duration_note = f"Duration: {entry.duration_formatted}\n" if entry.duration_formatted else ""
    return (
        f"You are the release copywriter for {studio_name}, an AI film and music studio.\n"
        "Write a crisp, atmospheric 1-2 sentence promo blurb (max 38 words) announcing this new YouTube drop.\n"
        "Rules:\n"
        "- No hashtags, no links, no emojis, no markdown, no quotes around the answer.\n"
        "- Sound confident, cinematic, and human — never generic marketing hype.\n"
        f"\nChannel: {entry.channel_name}\n"
        f"Format: {entry.release_type_label} ({entry.category})\n"
        f"{duration_note}"
        f"Title: {entry.title}\n"
        f"Description excerpt: {desc_excerpt or 'N/A'}\n"
    )


def _post_json(url: str, payload: dict, headers: dict[str, str], timeout: int = 20) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _generate_with_gemini(prompt: str, api_key: str, model: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.7,
            "maxOutputTokens": 120,
        },
    }
    data = _post_json(url, payload, {"x-goog-api-key": api_key})
    candidates = data.get("candidates") or []
    if not candidates:
        return ""
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = " ".join(str(p.get("text") or "") for p in parts).strip()
    return _normalize_caption(text)


def _generate_with_openai(prompt: str, api_key: str, model: str) -> str:
    url = "https://api.openai.com/v1/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You write crisp, cinematic release notes."},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 100,
        "temperature": 0.7,
    }
    data = _post_json(url, payload, {"Authorization": f"Bearer {api_key}"})
    choices = data.get("choices") or []
    if not choices:
        return ""
    text = str((choices[0].get("message") or {}).get("content") or "").strip()
    return _normalize_caption(text)


def _normalize_caption(text: str, max_chars: int = 280) -> str:
    cleaned = MULTISPACE_RE.sub(" ", text).strip().strip('"').strip("'")
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return f"{cut}…"


def generate_caption(
    entry: VideoEntry,
    config: RuntimeConfig,
    channel_ai_override: bool | None = None,
) -> tuple[str, str]:
    """Return (caption_text, source_label) where source_label is 'gemini' | 'openai' | 'description'."""
    use_ai = config.ai_captions if channel_ai_override is None else channel_ai_override
    provider = config.effective_llm_provider if use_ai else "none"

    if provider != "none":
        prompt = _build_prompt(entry, config.studio_name)
        try:
            if provider == "gemini":
                text = _generate_with_gemini(prompt, config.gemini_api_key, config.gemini_model)
            else:
                text = _generate_with_openai(prompt, config.openai_api_key, config.openai_model)
            if text:
                return text, provider
        except (urllib.error.URLError, urllib.error.HTTPError, KeyError, ValueError, TimeoutError):
            # Fall back smoothly so a flaky LLM call never blocks a release post.
            pass

    return clean_description(entry.description), "description"
