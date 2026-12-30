from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree as ET

import httpx
from rich.console import Console

from config import (
    HTTP_TIMEOUT,
    MAX_RETRIES,
    RAW_POSTS_PATH,
    RAW_POSTS_RETENTION_HOURS,
    RESULTS_DIR,
    RETRY_BASE_DELAY,
    RSS_URL,
    USER_AGENT,
)

console = Console()
DC_NS = {"dc": "http://purl.org/dc/elements/1.1/"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_iso(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_pub_date(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return utc_now_iso()
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return utc_now_iso()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def ensure_results_dir() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)


def load_raw_posts() -> list[dict[str, Any]]:
    if not RAW_POSTS_PATH.exists():
        return []
    posts: list[dict[str, Any]] = []
    with RAW_POSTS_PATH.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                posts.append(item)
    return posts


def _known_ids(posts: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    guids = {str(post.get("guid", "")).strip() for post in posts if post.get("guid")}
    links = {str(post.get("link", "")).strip() for post in posts if post.get("link")}
    guids.discard("")
    links.discard("")
    return guids, links


def fetch_rss_xml() -> str:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }
    last_error: Exception | None = None
    timeout = httpx.Timeout(HTTP_TIMEOUT)
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                response = client.get(RSS_URL)
                response.raise_for_status()
                text = response.text
                if "<rss" not in text[:500].lower() and "<feed" not in text[:500].lower():
                    raise ValueError("RSS response is not XML")
                return text
            except Exception as exc:  # noqa: BLE001 - retry network/XML failures
                last_error = exc
                if attempt >= MAX_RETRIES:
                    break
                delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
                console.print(
                    f"[yellow]RSS fetch failed ({attempt}/{MAX_RETRIES}): {exc}. "
                    f"Retry in {delay:.1f}s[/yellow]"
                )
                time.sleep(delay)
    raise RuntimeError(f"Failed to fetch RSS: {last_error}")


def parse_rss_items(xml_text: str) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    items: list[dict[str, Any]] = []
    fetched_at = utc_now_iso()
    for node in root.findall("./channel/item"):
        guid = (node.findtext("guid") or "").strip()
        link = (node.findtext("link") or "").strip()
        title = (node.findtext("title") or "").strip()
        description = (node.findtext("description") or "").strip()
        category = (node.findtext("category") or "").strip()
        author = (node.findtext("dc:creator", default="", namespaces=DC_NS) or "").strip()
        published_at = parse_pub_date(node.findtext("pubDate") or "")
        if not guid and link:
            guid = link.rstrip("/").rsplit("-", 2)[-2] if "/post-" in link else link
        if not guid or not link:
            continue
        items.append(
            {
                "guid": guid,
                "link": link,
                "title": title,
                "description": description,
                "category": category,
                "author": author,
                "published_at": published_at,
                "fetched_at": fetched_at,
            }
        )
    return items


def append_raw_posts(posts: list[dict[str, Any]]) -> None:
    if not posts:
        return
    ensure_results_dir()
    with RAW_POSTS_PATH.open("a", encoding="utf-8") as handle:
        for post in posts:
            handle.write(json.dumps(post, ensure_ascii=False) + "\n")


def _raw_post_stamp(post: dict[str, Any]) -> datetime | None:
    return parse_iso(str(post.get("published_at") or "")) or parse_iso(
        str(post.get("fetched_at") or "")
    )


def prune_raw_posts(posts: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    current = load_raw_posts() if posts is None else posts
    cutoff = datetime.now(timezone.utc) - timedelta(hours=RAW_POSTS_RETENTION_HOURS)
    kept: list[dict[str, Any]] = []
    for post in current:
        stamp = _raw_post_stamp(post)
        if stamp is None or stamp >= cutoff:
            kept.append(post)
    if len(kept) == len(current):
        return kept
    ensure_results_dir()
    tmp_path = RAW_POSTS_PATH.with_suffix(RAW_POSTS_PATH.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        for post in kept:
            handle.write(json.dumps(post, ensure_ascii=False) + "\n")
    tmp_path.replace(RAW_POSTS_PATH)
    removed = len(current) - len(kept)
    if removed:
        console.print(
            f"[cyan]Архив[/cyan]: удалено {removed} записей старше "
            f"{RAW_POSTS_RETENTION_HOURS:g} ч, осталось {len(kept)}"
        )
    return kept


def fetch_new_posts() -> list[dict[str, Any]]:
    ensure_results_dir()
    if not RAW_POSTS_PATH.exists():
        RAW_POSTS_PATH.touch()
    existing = load_raw_posts()
    known_guids, known_links = _known_ids(existing)
    xml_text = fetch_rss_xml()
    parsed = parse_rss_items(xml_text)
    fresh: list[dict[str, Any]] = []
    for post in parsed:
        guid = str(post["guid"])
        link = str(post["link"])
        if guid in known_guids or link in known_links:
            continue
        fresh.append(post)
        known_guids.add(guid)
        known_links.add(link)
    append_raw_posts(fresh)
    kept = prune_raw_posts(existing + fresh)
    console.print(
        f"[cyan]RSS[/cyan]: получено {len(parsed)}, новых {len(fresh)}, "
        f"в архиве {len(kept)}"
    )
    return fresh
