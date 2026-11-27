# truth-monitor extension
from __future__ import annotations

import asyncio
from datetime import datetime
import os
import re
from typing import Any
import xml.etree.ElementTree as ET
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import httpx


TRUTH_STATUSES_URL = "https://truthsocial.com/api/v1/accounts/107780257626128497/statuses"
TRUMPSTRUTH_FEED_URL = "https://trumpstruth.org/feed"


async def fetch_latest_posts() -> list[dict[str, Any]]:
    """Fetch and normalize recent public posts from the configured Truth Social account endpoint."""
    account_id = os.getenv("TRUTH_ACCOUNT_ID", "107780257626128497")
    url = f"https://truthsocial.com/api/v1/accounts/{account_id}/statuses"
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}
    params = {"limit": 40, "exclude_replies": "true"}
    proxy = os.getenv("HTTP_PROXY") or None
    last_error: Exception | None = None

    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=20.0, proxy=proxy, headers=headers) as client:
                response = await client.get(url, params=params)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, list):
                    raise ValueError("Truth Social statuses response is not a list")
                posts = [_normalize_status(item) for item in payload if isinstance(item, dict)]
                if _trumpstruth_fallback_enabled():
                    try:
                        archived_posts = await _fetch_latest_posts_from_trumpstruth_archive(proxy=proxy)
                        posts = _merge_archive_metadata(posts, archived_posts)
                    except (AttributeError, httpx.HTTPError, ValueError, ET.ParseError):
                        # The primary account endpoint remains authoritative for content.
                        # Archive enrichment is best-effort and must not block collection.
                        pass
                return posts
        except (httpx.HTTPError, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                await asyncio.sleep(5)

    if _trumpstruth_fallback_enabled():
        try:
            return await _fetch_latest_posts_from_trumpstruth_archive(proxy=proxy)
        except (httpx.HTTPError, ValueError, ET.ParseError) as exc:
            last_error = exc

    if last_error is not None:
        raise last_error
    return []


def _normalize_status(status: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Truth Social status object into the truth-monitor internal shape."""
    media = status.get("media_attachments") or []
    media_urls = []
    media_descriptions: list[str] = []
    media_types: list[str] = []
    for item in media:
        if not isinstance(item, dict):
            continue
        media_url = item.get("url") or item.get("remote_url") or item.get("preview_url")
        if media_url:
            media_urls.append(str(media_url))
        media_type = item.get("type")
        if media_type:
            media_types.append(str(media_type))
        description = str(item.get("description") or "").strip()
        if description:
            media_descriptions.append(description)
    content_text = _html_to_text(str(status.get("content") or ""))
    quote = status.get("quote") if isinstance(status.get("quote"), dict) else None
    reblog = status.get("reblog") if isinstance(status.get("reblog"), dict) else None
    quote_text = _status_child_text(quote)
    reblog_text = _status_child_text(reblog)
    text = _status_text(content_text, quote_text=quote_text, reblog_text=reblog_text, media_descriptions=media_descriptions)
    return {
        "id": str(status.get("id") or ""),
        "url": str(status.get("url") or status.get("uri") or ""),
        "text": text,
        "created_at": str(status.get("created_at") or ""),
        "media_urls": media_urls,
        "metadata": {
            "content_text": content_text,
            "quote_status_id": _status_id(quote) or str(status.get("quote_id") or "") or _quoted_status_id(content_text),
            "quote_url": _status_url(quote) or _quoted_status_url(content_text),
            "quote_text": quote_text,
            "reblog_status_id": _status_id(reblog),
            "reblog_url": _status_url(reblog),
            "reblog_text": reblog_text,
            "media_descriptions": media_descriptions,
            "media_types": media_types,
            "text_source": _text_source(text, content_text, quote_text, reblog_text, media_descriptions),
        },
    }


def _html_to_text(html: str) -> str:
    """Convert Truth Social HTML content into plain text."""
    soup = BeautifulSoup(html, "html.parser")
    for anchor in soup.find_all("a"):
        anchor.decompose()
    text = soup.get_text(" ", strip=True)
    text = re.sub(r"https?\s*:\s*//\S+", "", text)
    text = re.sub(r"\b[a-z0-9.-]+\s*/\s*\S+", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def _status_child_text(status: dict[str, Any] | None) -> str:
    if not status:
        return ""
    parts = [
        _html_to_text(str(status.get("content") or "")),
        _html_to_text(str(status.get("title") or "")),
        _html_to_text(str(status.get("spoiler_text") or "")),
    ]
    media = status.get("media_attachments") or []
    for item in media:
        if isinstance(item, dict) and item.get("description"):
            parts.append(str(item["description"]))
    return _join_distinct(parts)


def _status_text(content_text: str, *, quote_text: str, reblog_text: str, media_descriptions: list[str]) -> str:
    text = content_text.strip()
    if _is_bare_repost_marker(text):
        additions = [quote_text, reblog_text, *media_descriptions]
        enriched = _join_distinct(additions)
        return f"RT: {enriched}".strip() if enriched else text
    return _join_distinct([text, quote_text, reblog_text, *media_descriptions])


def _is_bare_repost_marker(text: str) -> bool:
    normalized = re.sub(r"https?\s*:\s*//\S+", "", text or "", flags=re.IGNORECASE)
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    return normalized in {"rt", "rt:", "retruth", "repost", "shared post"}


def _join_distinct(parts: list[str]) -> str:
    seen: set[str] = set()
    joined: list[str] = []
    for part in parts:
        cleaned = re.sub(r"\s+", " ", str(part or "")).strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        joined.append(cleaned)
    return " ".join(joined).strip()


def _status_id(status: dict[str, Any] | None) -> str:
    return str((status or {}).get("id") or "")


def _status_url(status: dict[str, Any] | None) -> str:
    return str((status or {}).get("url") or (status or {}).get("uri") or "")


def _quoted_status_url(text: str) -> str:
    match = re.search(r"https?://truthsocial\.com/\S+", text or "", flags=re.IGNORECASE)
    return match.group(0) if match else ""


def _quoted_status_id(text: str) -> str:
    match = re.search(r"/statuses/(\d+)", text or "")
    return match.group(1) if match else ""


def _text_source(text: str, content_text: str, quote_text: str, reblog_text: str, media_descriptions: list[str]) -> str:
    if quote_text and quote_text in text:
        return "quote"
    if reblog_text and reblog_text in text:
        return "reblog"
    if any(description and description in text for description in media_descriptions):
        return "media_description"
    if content_text and content_text in text:
        return "content"
    return "empty"


def _trumpstruth_fallback_enabled() -> bool:
    return os.getenv("TRUMPSTRUTH_FALLBACK_ENABLED", "true").strip().lower() not in {"0", "false", "no"}


def _merge_archive_metadata(
    posts: list[dict[str, Any]],
    archived_posts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach archive URLs without replacing account-endpoint text or media."""
    archive_by_id = {
        str(item.get("id") or ""): item
        for item in archived_posts
        if item.get("id") and item.get("archive_url")
    }
    for post in posts:
        archived = archive_by_id.get(str(post.get("id") or ""))
        if archived and not post.get("archive_url"):
            post["archive_url"] = str(archived["archive_url"])
    return posts


async def _fetch_latest_posts_from_trumpstruth_archive(*, proxy: str | None = None) -> list[dict[str, Any]]:
    """Fetch latest archived @realDonaldTrump posts from Trump's Truth RSS.

    This fallback avoids scraping Truth Social pages directly when Cloudflare blocks the
    account API. The RSS feed includes the original Truth Social URL and post id.
    """
    archive_url = os.getenv("TRUMPSTRUTH_FEED_URL", TRUMPSTRUTH_FEED_URL)
    target_date = os.getenv("TRUMPSTRUTH_TARGET_DATE") or _today_in_configured_timezone()
    separator = "&" if "?" in archive_url else "?"
    feed_url = f"{archive_url}{separator}{urlencode({'start_date': target_date, 'end_date': target_date})}"
    headers = {"User-Agent": os.getenv("TRUMPSTRUTH_USER_AGENT", "TrumpPlus/1.0 compliant-source-review")}

    async with httpx.AsyncClient(timeout=20.0, proxy=proxy, headers=headers, follow_redirects=True) as client:
        response = await client.get(feed_url)
        response.raise_for_status()
        return _normalize_trumpstruth_feed(response.text)


def _today_in_configured_timezone() -> str:
    timezone_name = os.getenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York")
    return datetime.now(ZoneInfo(timezone_name)).date().isoformat()


def _normalize_trumpstruth_feed(xml_text: str) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    ns = {"truth": "https://truthsocial.com/ns"}
    posts: list[dict[str, Any]] = []
    for item in root.findall(".//item"):
        archive_url = (item.findtext("link") or "").strip()
        original_url = (item.findtext("truth:originalUrl", namespaces=ns) or archive_url).strip()
        original_id = (item.findtext("truth:originalId", namespaces=ns) or _id_from_url(original_url) or _id_from_url(archive_url) or "").strip()
        title_text = _html_to_text(item.findtext("title") or "")
        description_text = _html_to_text(item.findtext("description") or "")
        text = title_text or description_text
        created_at = _parse_rss_pubdate(item.findtext("pubDate"))
        if not original_id or not text:
            continue
        posts.append(
            {
                "id": original_id,
                "url": original_url,
                "archive_url": archive_url,
                "text": text,
                "created_at": created_at,
                "media_urls": [],
                "source_adapter": "trumpstruth_archive_rss",
            }
        )
    return posts


def _parse_rss_pubdate(value: str | None) -> str:
    if not value:
        return ""
    from email.utils import parsedate_to_datetime

    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return ""
    return parsed.isoformat()


def _id_from_url(value: str) -> str | None:
    cleaned = (value or "").rstrip("/")
    if not cleaned:
        return None
    return cleaned.rsplit("/", 1)[-1] or None
