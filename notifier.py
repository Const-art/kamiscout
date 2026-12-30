from __future__ import annotations

import html
import time
from typing import Any

import httpx
from rich.console import Console

from config import (
    HTTP_TIMEOUT,
    MAX_RETRIES,
    RETRY_BASE_DELAY,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    USER_AGENT,
    telegram_enabled,
)

console = Console()
TELEGRAM_LIMIT = 4000


def _clip(text: str, limit: int = TELEGRAM_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def format_telegram_message(item: dict[str, Any]) -> str:
    keywords = item.get("matched_keywords") or []
    if isinstance(keywords, str):
        tags = keywords
    else:
        tags = ", ".join(str(tag) for tag in keywords)
    tags = html.escape(tags or "—")
    link = html.escape(str(item.get("link") or ""))
    category = html.escape(str(item.get("category") or "—"))
    if item.get("fallback"):
        title = html.escape(str(item.get("title_orig") or item.get("title_ru") or "Без заголовка"))
        summary = html.escape(str(item.get("summary_ru") or "В ленте нет описания"))
        body = (
            f"<b>[Без перевода] {title}</b>\n"
            f"<b>Оригинал:</b> {summary}\n"
            f"<b>Теги / Раздел:</b> {tags} / {category}\n"
            f"{link}"
        )
        return _clip(body)
    deal_type = html.escape(str(item.get("deal_type") or "Обсуждение"))
    title = html.escape(str(item.get("title_ru") or item.get("title_orig") or "Без заголовка"))
    summary = html.escape(str(item.get("summary_ru") or "Краткое содержание недоступно."))
    price = html.escape(str(item.get("price_ru") or "Не указана"))
    price_note = str(item.get("price_note_ru") or "").strip()
    warranty = str(item.get("warranty_ru") or "").strip()
    delivery = str(item.get("delivery_ru") or "").strip()
    contact = html.escape(str(item.get("contact_info") or "Только через ЛС на форуме"))
    lines = [
        f"<b>[{deal_type}] {title}</b>",
        f"<b>Суть:</b> {summary}",
        f"<b>Цена:</b> {price}",
    ]
    if price_note:
        lines.append(f"<b>Условия цены:</b> {html.escape(price_note)}")
    if warranty:
        lines.append(f"<b>Гарантия:</b> {html.escape(warranty)}")
    if delivery:
        lines.append(f"<b>Передача:</b> {html.escape(delivery)}")
    lines.extend(
        [
            f"<b>Связь:</b> {contact}",
            f"<b>Теги / Раздел:</b> {tags} / {category}",
            link,
        ]
    )
    return _clip("\n".join(lines))


def send_telegram_message(text: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    headers = {"User-Agent": USER_AGENT}
    last_error: Exception | None = None
    timeout = httpx.Timeout(HTTP_TIMEOUT)
    with httpx.Client(timeout=timeout, headers=headers) as client:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                response = client.post(url, json=payload)
                response.raise_for_status()
                data = response.json()
                if not data.get("ok"):
                    raise RuntimeError(data.get("description") or "Telegram API error")
                return
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt >= MAX_RETRIES:
                    break
                delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
                console.print(
                    f"[yellow]Telegram send failed ({attempt}/{MAX_RETRIES}): {exc}. "
                    f"Retry in {delay:.1f}s[/yellow]"
                )
                time.sleep(delay)
    raise RuntimeError(f"Failed to send Telegram message: {last_error}")


def notify_matches(items: list[dict[str, Any]]) -> int:
    if not items:
        return 0
    if not telegram_enabled():
        console.print("[dim]Telegram не настроен — уведомления пропущены[/dim]")
        return 0
    sent = 0
    for item in items:
        send_telegram_message(format_telegram_message(item))
        sent += 1
    console.print(f"[green]Telegram[/green]: отправлено {sent}")
    return sent
