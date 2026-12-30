from __future__ import annotations

import re
from typing import Any

import httpx
from rich.console import Console

from config import HTTP_TIMEOUT, USER_AGENT

console = Console()

SLANG_REPLACEMENTS = (
    ("哈基米", "Gemini"),
    ("拼车", "складчина"),
    ("上车", "войти в складчину"),
    ("合租", "совместная аренда"),
    ("独享", "индивидуальный аккаунт"),
    ("成品号", "готовый аккаунт"),
    ("成品", "готовый аккаунт"),
    ("代充", "пополнение/активация"),
    ("发卡", "магазин автовыдачи"),
    ("反重力", "антигравити"),
    ("质保", "гарантия"),
    ("翻车", "слёт аккаунта"),
    ("交付", " передача"),
)

DEAL_TYPES = ("Продажа", "Складчина", "Куплю/Ищу", "Обсуждение")
DEFAULT_CONTACT = "Только через ЛС на форуме"
MISSING_IN_FEED = "В ленте не указано"
FX_URL = "https://open.er-api.com/v6/latest/USD"

PRICE_RE = re.compile(
    r"(?P<amount>\d+(?:[.,]\d+)?)\s*(?P<currency>刀|美元|USD|\$|R|元|人民币|CNY|¥|欧|EUR|€|₽|руб)",
    re.IGNORECASE,
)

_FX_CACHE: dict[str, float] | None = None


def apply_slang(text: str) -> str:
    result = text or ""
    for source, target in SLANG_REPLACEMENTS:
        result = result.replace(source, target)
    result = re.sub(r"(?<=\d)\s*刀", " USD", result)
    result = re.sub(r"(?<=\d)\s*[R元]", " CNY", result)
    result = re.sub(r"(?<![A-Za-z])rt(?![A-Za-z])", "refresh token", result, flags=re.IGNORECASE)
    return result


def local_deal_hint(title: str, description: str) -> str | None:
    text = f"{title}\n{description}"
    buy_markers = ("求购", "【收】", "[收]", "收购")
    if any(marker in text for marker in buy_markers):
        return "Куплю/Ищу"
    if title.strip().startswith("收") or title.strip().startswith("【收"):
        return "Куплю/Ищу"
    if any(marker in text for marker in ("拼车", "上车", "合租")):
        return "Складчина"
    if any(marker in text for marker in ("出", "出售", "转让", "需要的来")):
        return "Продажа"
    return None


def normalize_currency(raw: str) -> str:
    value = (raw or "").strip().upper()
    mapping = {
        "刀": "USD",
        "美元": "USD",
        "USD": "USD",
        "$": "USD",
        "R": "CNY",
        "元": "CNY",
        "人民币": "CNY",
        "CNY": "CNY",
        "¥": "CNY",
        "欧": "EUR",
        "EUR": "EUR",
        "€": "EUR",
        "₽": "RUB",
        "РУБ": "RUB",
        "RUB": "RUB",
    }
    return mapping.get(value, mapping.get(raw.strip(), value or ""))


def parse_amount(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip().replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def extract_price_fallback(title: str, description: str) -> tuple[float | None, str]:
    text = f"{title}\n{description}"
    match = PRICE_RE.search(text)
    if not match:
        leading = re.match(r"\s*(\d+(?:[.,]\d+)?)\s*出", title or "")
        if leading:
            return parse_amount(leading.group(1)), "CNY"
        return None, ""
    amount = parse_amount(match.group("amount"))
    currency = normalize_currency(match.group("currency"))
    return amount, currency


WARRANTY_PRICE_RE = re.compile(
    r"(?:质保| гарантия)[就]?\s*(\d+(?:[.,]\d+)?)\s*(刀|美元|USD|\$|R|元|人民币|CNY|¥)?",
    re.IGNORECASE,
)


def extract_warranty_price(title: str, description: str) -> tuple[float | None, str]:
    text = f"{title}\n{description}"
    match = WARRANTY_PRICE_RE.search(text)
    if not match:
        return None, ""
    amount = parse_amount(match.group(1))
    currency = normalize_currency(match.group(2) or "CNY")
    return amount, currency


def fetch_fx_rates() -> dict[str, float]:
    global _FX_CACHE
    if _FX_CACHE is not None:
        return _FX_CACHE
    rates = {"USD": 1.0}
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT}) as client:
            response = client.get(FX_URL)
            response.raise_for_status()
            payload = response.json()
        raw_rates = payload.get("rates") or {}
        for code in ("CNY", "RUB", "EUR", "USD"):
            value = raw_rates.get(code)
            if isinstance(value, (int, float)) and value > 0:
                rates[code] = float(value)
        if "CNY" not in rates or "RUB" not in rates:
            raise ValueError("FX payload missing CNY or RUB")
        _FX_CACHE = rates
        console.print(
            f"[dim]Курс[/dim]: 1 USD = {rates['CNY']:.4f} CNY, {rates['RUB']:.4f} RUB"
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[yellow]Курс валют недоступен, пересчёт отключён: {exc}[/yellow]")
        _FX_CACHE = {}
    return _FX_CACHE


def _to_usd(amount: float, currency: str, rates: dict[str, float]) -> float | None:
    if not rates:
        return None
    if currency == "USD":
        return amount
    unit = rates.get(currency)
    if not unit:
        return None
    return amount / unit


def format_price_ru(amount: float | None, currency: str, rates: dict[str, float] | None = None) -> str:
    if amount is None or not currency:
        return "Не указана"
    currency = normalize_currency(currency)
    amount_text = f"{amount:g}"
    base = f"{amount_text} {currency}"
    fx = rates if rates is not None else fetch_fx_rates()
    usd = _to_usd(amount, currency, fx)
    if usd is None:
        return base
    rub_rate = fx.get("RUB")
    parts: list[str] = []
    if currency != "USD":
        parts.append(f"~${usd:.0f}" if usd >= 10 else f"~${usd:.2f}")
    if rub_rate:
        rub = usd * rub_rate
        parts.append(f"~{rub:.0f} ₽")
    if not parts:
        return base
    return f"{base} ({' / '.join(parts)})"


def normalize_deal_type(raw: str, hint: str | None = None) -> str:
    value = (raw or "").strip()
    aliases = {
        "продажа": "Продажа",
        "sell": "Продажа",
        "sale": "Продажа",
        "складчина": "Складчина",
        "carpool": "Складчина",
        "share": "Складчина",
        "куплю/ищу": "Куплю/Ищу",
        "куплю": "Куплю/Ищу",
        "ищу": "Куплю/Ищу",
        "buy": "Куплю/Ищу",
        "обсуждение": "Обсуждение",
        "discussion": "Обсуждение",
    }
    normalized = aliases.get(value.casefold(), value)
    if normalized in DEAL_TYPES:
        return normalized
    if hint in DEAL_TYPES:
        return hint
    return "Обсуждение"


def infer_is_offer(deal_type: str, raw_flag: Any) -> bool:
    if isinstance(raw_flag, bool):
        return raw_flag
    if isinstance(raw_flag, str) and raw_flag.strip():
        lowered = raw_flag.strip().casefold()
        if lowered in {"true", "1", "yes", "да"}:
            return True
        if lowered in {"false", "0", "no", "нет"}:
            return False
    return deal_type in {"Продажа", "Складчина"}
