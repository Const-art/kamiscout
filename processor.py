from __future__ import annotations

import csv
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from openai import OpenAI
from rich.console import Console

from config import (
    DOC_TEXT_LIMIT,
    FRESHNESS_HOURS,
    KEYWORDS_PATH,
    LATEST_PATH,
    MAX_RETRIES,
    ALLOWED_DEAL_TYPES,
    SEED_ON_EMPTY_STATE,
    OPENROUTER_API_KEY,
    OPENROUTER_BASE_URL,
    OPENROUTER_HEADERS,
    OPENROUTER_MODEL,
    REPORT_PATH,
    REPORT_RETENTION_HOURS,
    RESULTS_DIR,
    RETRY_BASE_DELAY,
    STATE_MAX_ENTRIES,
    STATE_PATH,
    STATE_RETENTION_HOURS,
)
from fetcher import ensure_results_dir, load_raw_posts, utc_now_iso
from notifier import notify_matches
from offers import (
    DEFAULT_CONTACT,
    MISSING_IN_FEED,
    apply_slang,
    extract_price_fallback,
    extract_warranty_price,
    fetch_fx_rates,
    format_price_ru,
    infer_is_offer,
    local_deal_hint,
    local_reject_reason,
    normalize_currency,
    normalize_deal_type,
    parse_amount,
)

console = Console()
EXPORT_FIELDS = [
    "published_at",
    "category",
    "author",
    "title_orig",
    "title_ru",
    "summary_ru",
    "deal_type",
    "is_offer",
    "price_ru",
    "price_note_ru",
    "warranty_ru",
    "delivery_ru",
    "contact_info",
    "matched_keywords",
    "fallback",
    "link",
]
JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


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


def atomic_write(path: Path, text: str) -> None:
    ensure_results_dir()
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def load_keywords(path: Path = KEYWORDS_PATH) -> list[str]:
    if not path.exists():
        console.print(f"[yellow]Файл ключевых слов не найден: {path}[/yellow]")
        return []
    keywords: list[str] = []
    seen: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split(",")] if "," in line else [line]
        for part in parts:
            key = part.casefold()
            if part and key not in seen:
                keywords.append(part)
                seen.add(key)
    return keywords


def load_state() -> dict[str, str]:
    if not STATE_PATH.exists():
        return {}
    try:
        payload = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        console.print("[yellow]state.json повреждён, состояние будет собрано заново[/yellow]")
        return {}
    seen = payload.get("seen", payload if isinstance(payload, dict) else {})
    if not isinstance(seen, dict):
        return {}
    cleaned: dict[str, str] = {}
    for guid, stamp in seen.items():
        guid_s = str(guid).strip()
        if guid_s:
            cleaned[guid_s] = str(stamp)
    return cleaned


def prune_state(seen: dict[str, str]) -> dict[str, str]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=STATE_RETENTION_HOURS)
    kept: list[tuple[str, str, datetime]] = []
    for guid, stamp in seen.items():
        parsed = parse_iso(stamp) or datetime.now(timezone.utc)
        if parsed >= cutoff:
            kept.append((guid, stamp, parsed))
    kept.sort(key=lambda item: item[2], reverse=True)
    if len(kept) > STATE_MAX_ENTRIES:
        kept = kept[:STATE_MAX_ENTRIES]
    return {guid: stamp for guid, stamp, _ in kept}


def save_state(seen: dict[str, str]) -> None:
    pruned = prune_state(seen)
    payload = {
        "updated_at": utc_now_iso(),
        "retention_hours": STATE_RETENTION_HOURS,
        "count": len(pruned),
        "seen": pruned,
    }
    atomic_write(STATE_PATH, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def is_fresh(post: dict[str, Any], now: datetime) -> bool:
    published = parse_iso(str(post.get("published_at") or ""))
    if published is None:
        return True
    return published >= now - timedelta(hours=FRESHNESS_HOURS)


def match_keywords(post: dict[str, Any], keywords: list[str]) -> list[str]:
    haystack = f"{post.get('title') or ''}\n{post.get('description') or ''}".casefold()
    matched: list[str] = []
    for keyword in keywords:
        if keyword.casefold() in haystack:
            matched.append(keyword)
    return matched


def extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    fenced = JSON_FENCE_RE.search(raw)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        data = json.loads(raw[start : end + 1])
        if isinstance(data, dict):
            return data
    raise ValueError("LLM response is not a JSON object")


def analyze_post(client: OpenAI, post: dict[str, Any], rates: dict[str, float]) -> dict[str, Any]:
    title = str(post.get("title") or "").strip()
    description = str(post.get("description") or "").strip()[:DOC_TEXT_LIMIT]
    hint = local_deal_hint(title, description)
    prompt = (
        "Разбери объявление с форума NodeSeek и верни только JSON без markdown.\n"
        "Схема:\n"
        "{\n"
        '  "title_ru": "...",\n'
        '  "summary_ru": "...",\n'
        '  "deal_type": "Продажа | Складчина | Куплю/Ищу | Обсуждение",\n'
        '  "is_offer": true,\n'
        '  "price_amount": 50,\n'
        '  "price_currency": "CNY",\n'
        '  "price_note_ru": "...",\n'
        '  "warranty_ru": "...",\n'
        '  "delivery_ru": "...",\n'
        '  "contact_info": "..."\n'
        "}\n"
        "Правила:\n"
        "- Переведи заголовок и суть на русский, расшифруй сленг: "
        "哈基米=Gemini, 刀=USD, R/元=CNY, 拼车/上车=складчина, 合租=совместная аренда, "
        "独享=индивидуальный аккаунт, 成品号=готовый аккаунт, 代充=пополнение/активация, "
        "发卡=магазин автовыдачи, 反重力=антигравити, 质保=гарантия, 翻车=слёт аккаунта, "
        "rt=refresh token, 交付=передача.\n"
        "- summary_ru: 1–2 предложения, что продают и срок.\n"
        "- Нельзя выкидывать цену, вторую цену, гарантию, возврат и состав передачи.\n"
        "- price_note_ru: развилка цены, например без гарантии / с гарантией. Иначе пустая строка.\n"
        "- warranty_ru: гарантия, возврат, условия при слете. Иначе пустая строка.\n"
        "- delivery_ru: что передают, например логин, пароль, 2FA, refresh token. Иначе пустая строка.\n"
        "- deal_type только из списка выше.\n"
        "- is_offer=true только для прямой продажи готового аккаунта, подписки, "
        "ключа активации или API-кредитов.\n"
        "- is_offer=false для Куплю/Ищу (求购/收), складчины, обсуждения, "
        "пополнения/代充, а также рекламы и продажи VPS, VPN, прокси, хостинга, "
        "трафика, серверов и узлов.\n"
        "- Раздел info сам по себе не запрещает продажу: кредиты API и аккаунты "
        "в info могут быть is_offer=true.\n"
        "- price_amount — число или null. price_currency: CNY, USD, EUR, RUB или пустая строка.\n"
        "- Не пересчитывай валюту в доллары и рубли.\n"
        "- contact_info: Telegram, WeChat, QQ или ссылка на магазин, если они есть в тексте. "
        "Иначе пустая строка.\n"
        f"- Локальная подсказка типа сделки: {hint or 'нет'}.\n\n"
        f"Раздел форума: {post.get('category') or 'нет'}\n"
        f"Заголовок: {title}\n"
        f"Текст: {description or 'нет описания'}"
    )
    last_error: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = client.chat.completions.create(
                model=OPENROUTER_MODEL,
                temperature=0.2,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Ты аналитик объявлений NodeSeek. "
                            "Отвечай только валидным JSON без markdown."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            )
            content = response.choices[0].message.content or ""
            data = extract_json_object(content)
            return normalize_analysis(post, data, rates, hint)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt >= MAX_RETRIES:
                break
            delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
            console.print(
                f"[yellow]Разбор не удался ({attempt}/{MAX_RETRIES}): {exc}. "
                f"Retry in {delay:.1f}s[/yellow]"
            )
            time.sleep(delay)
    raise RuntimeError(f"Не удалось разобрать пост {post.get('guid')}: {last_error}")


def normalize_analysis(
    post: dict[str, Any],
    data: dict[str, Any],
    rates: dict[str, float],
    hint: str | None,
) -> dict[str, Any]:
    title = str(post.get("title") or "").strip()
    description = str(post.get("description") or "").strip()
    title_ru = apply_slang(str(data.get("title_ru") or "").strip() or title)
    summary_ru = apply_slang(
        str(data.get("summary_ru") or "").strip() or (description or title)
    )
    deal_type = normalize_deal_type(str(data.get("deal_type") or ""), hint)
    is_offer = infer_is_offer(deal_type, data.get("is_offer"))
    reject_reason = local_reject_reason(post)
    if hint == "Куплю/Ищу" or reject_reason == "куплю/ищу":
        deal_type = "Куплю/Ищу"
        is_offer = False
    elif reject_reason == "складчина" or hint == "Складчина":
        deal_type = "Складчина"
        is_offer = False
    elif reject_reason:
        if deal_type == "Продажа":
            deal_type = "Обсуждение"
        is_offer = False
    elif deal_type not in ALLOWED_DEAL_TYPES:
        is_offer = False
    amount = parse_amount(data.get("price_amount"))
    currency = normalize_currency(str(data.get("price_currency") or ""))
    if amount is None or not currency:
        fallback_amount, fallback_currency = extract_price_fallback(title, description)
        amount = amount if amount is not None else fallback_amount
        currency = currency or fallback_currency
    contact = str(data.get("contact_info") or "").strip() or DEFAULT_CONTACT
    price_note = apply_slang(str(data.get("price_note_ru") or "").strip())
    warranty = apply_slang(str(data.get("warranty_ru") or "").strip())
    delivery = apply_slang(str(data.get("delivery_ru") or "").strip())
    warranty_amount, warranty_currency = extract_warranty_price(title, description)
    if warranty_amount is not None:
        warranty_price = format_price_ru(warranty_amount, warranty_currency or currency or "CNY", rates)
        amount_token = f"{warranty_amount:g}"
        if amount_token not in price_note:
            extra = f"с гарантией {warranty_price}"
            price_note = f"{price_note}; {extra}".strip("; ").strip()
        elif warranty_price not in price_note:
            converted = warranty_price[warranty_price.index("("):] if "(" in warranty_price else warranty_price
            price_note = f"{price_note} {converted}"
        if amount_token not in warranty:
            warranty = f"{warranty}; цена с гарантией {warranty_price}".strip("; ").strip()
        elif warranty_price not in warranty:
            converted = warranty_price[warranty_price.index("("):] if "(" in warranty_price else warranty_price
            warranty = f"{warranty} {converted}"
    if is_offer:
        warranty = warranty or MISSING_IN_FEED
        delivery = delivery or MISSING_IN_FEED
    return {
        "title_ru": title_ru,
        "summary_ru": summary_ru,
        "deal_type": deal_type,
        "is_offer": is_offer,
        "price_ru": format_price_ru(amount, currency, rates),
        "price_note_ru": price_note,
        "warranty_ru": warranty,
        "delivery_ru": delivery,
        "contact_info": contact,
    }


def build_record(post: dict[str, Any], matched: list[str], analysis: dict[str, Any]) -> dict[str, Any]:
    return {
        "published_at": post.get("published_at") or "",
        "category": post.get("category") or "",
        "author": post.get("author") or "",
        "title_orig": post.get("title") or "",
        "title_ru": analysis.get("title_ru") or "",
        "summary_ru": analysis.get("summary_ru") or "",
        "deal_type": analysis.get("deal_type") or "",
        "is_offer": bool(analysis.get("is_offer")),
        "price_ru": analysis.get("price_ru") or "Не указана",
        "price_note_ru": analysis.get("price_note_ru") or "",
        "warranty_ru": analysis.get("warranty_ru") or "",
        "delivery_ru": analysis.get("delivery_ru") or "",
        "contact_info": analysis.get("contact_info") or DEFAULT_CONTACT,
        "matched_keywords": matched,
        "fallback": False,
        "link": post.get("link") or "",
        "guid": post.get("guid") or "",
    }


def build_fallback_record(
    post: dict[str, Any],
    matched: list[str],
    error: Exception,
) -> dict[str, Any]:
    title = str(post.get("title") or "").strip() or "Без заголовка"
    description = str(post.get("description") or "").strip() or "В ленте нет описания"
    reject_reason = local_reject_reason(post)
    return {
        "published_at": post.get("published_at") or "",
        "category": post.get("category") or "",
        "author": post.get("author") or "",
        "title_orig": title,
        "title_ru": title,
        "summary_ru": description,
        "deal_type": "Без перевода",
        "is_offer": reject_reason is None,
        "price_ru": "Не указана",
        "price_note_ru": "",
        "warranty_ru": "",
        "delivery_ru": "",
        "contact_info": DEFAULT_CONTACT,
        "matched_keywords": matched,
        "fallback": True,
        "fallback_error": str(error),
        "reject_reason": reject_reason or "",
        "link": post.get("link") or "",
        "guid": post.get("guid") or "",
    }


def build_skip_record(
    post: dict[str, Any],
    matched: list[str],
    reason: str,
) -> dict[str, Any]:
    title = str(post.get("title") or "").strip() or "Без заголовка"
    hint = local_deal_hint(title, str(post.get("description") or ""))
    deal_type = hint or ("Складчина" if reason == "складчина" else "Обсуждение")
    if reason == "куплю/ищу":
        deal_type = "Куплю/Ищу"
    return {
        "published_at": post.get("published_at") or "",
        "category": post.get("category") or "",
        "author": post.get("author") or "",
        "title_orig": title,
        "title_ru": title,
        "summary_ru": f"Локальный отсев: {reason}",
        "deal_type": deal_type,
        "is_offer": False,
        "price_ru": "Не указана",
        "price_note_ru": "",
        "warranty_ru": "",
        "delivery_ru": "",
        "contact_info": DEFAULT_CONTACT,
        "matched_keywords": matched,
        "fallback": False,
        "reject_reason": reason,
        "link": post.get("link") or "",
        "guid": post.get("guid") or "",
    }


def should_notify(record: dict[str, Any]) -> bool:
    if record.get("reject_reason"):
        return False
    if record.get("fallback"):
        return bool(record.get("is_offer"))
    return bool(record.get("is_offer")) and str(record.get("deal_type") or "") in ALLOWED_DEAL_TYPES


def export_latest(records: list[dict[str, Any]]) -> None:
    public = [{field: record.get(field) for field in EXPORT_FIELDS} for record in records]
    atomic_write(LATEST_PATH, json.dumps(public, ensure_ascii=False, indent=2) + "\n")


def _csv_row(record: dict[str, Any]) -> dict[str, Any]:
    row = {field: record.get(field, "") for field in EXPORT_FIELDS}
    keywords = row["matched_keywords"]
    if isinstance(keywords, list):
        row["matched_keywords"] = ", ".join(str(item) for item in keywords)
    if isinstance(row.get("is_offer"), bool):
        row["is_offer"] = "true" if row["is_offer"] else "false"
    if isinstance(row.get("fallback"), bool):
        row["fallback"] = "true" if row["fallback"] else "false"
    return row


def migrate_report_file() -> None:
    if not REPORT_PATH.exists() or REPORT_PATH.stat().st_size == 0:
        return
    with REPORT_PATH.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or []
        if list(fieldnames) == EXPORT_FIELDS:
            return
        rows = list(reader)
    with REPORT_PATH.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=EXPORT_FIELDS)
        writer.writeheader()
        for old in rows:
            writer.writerow(_csv_row(old))
    console.print("[cyan]CSV[/cyan]: заголовок report.csv обновлён под новые поля")


def ensure_report_file() -> None:
    ensure_results_dir()
    if REPORT_PATH.exists() and REPORT_PATH.stat().st_size > 0:
        migrate_report_file()
        return
    with REPORT_PATH.open("w", encoding="utf-8-sig", newline="") as handle:
        csv.DictWriter(handle, fieldnames=EXPORT_FIELDS).writeheader()


def append_report(records: list[dict[str, Any]]) -> None:
    if not records:
        return
    ensure_report_file()
    with REPORT_PATH.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=EXPORT_FIELDS)
        for record in records:
            writer.writerow(_csv_row(record))


def prune_report() -> None:
    if not REPORT_PATH.exists() or REPORT_PATH.stat().st_size == 0:
        return
    cutoff = datetime.now(timezone.utc) - timedelta(hours=REPORT_RETENTION_HOURS)
    with REPORT_PATH.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or EXPORT_FIELDS)
        rows = list(reader)
    kept: list[dict[str, Any]] = []
    for row in rows:
        stamp = parse_iso(str(row.get("published_at") or ""))
        if stamp is None or stamp >= cutoff:
            kept.append(row)
    removed = len(rows) - len(kept)
    if not removed:
        return
    tmp_path = REPORT_PATH.with_suffix(REPORT_PATH.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in kept:
            writer.writerow({field: row.get(field, "") for field in fieldnames})
    tmp_path.replace(REPORT_PATH)
    console.print(
        f"[cyan]CSV[/cyan]: удалено {removed} записей старше "
        f"{REPORT_RETENTION_HOURS:g} ч, осталось {len(kept)}"
    )


def make_client() -> OpenAI:
    if not OPENROUTER_API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY не задан")
    return OpenAI(
        api_key=OPENROUTER_API_KEY,
        base_url=OPENROUTER_BASE_URL,
        default_headers=OPENROUTER_HEADERS,
    )


def process_posts(*, write_latest: bool = True) -> list[dict[str, Any]]:
    ensure_results_dir()
    ensure_report_file()
    prune_report()
    keywords = load_keywords()
    seen = load_state()
    if SEED_ON_EMPTY_STATE and not seen:
        posts = load_raw_posts()
        for post in posts:
            guid = str(post.get("guid") or "").strip()
            if guid:
                seen[guid] = utc_now_iso()
        save_state(seen)
        if write_latest:
            export_latest([])
        console.print(
            f"[yellow]Пустое состояние[/yellow]: запомнил {len(seen)} guid без уведомлений"
        )
        return []
    if not keywords:
        console.print("[yellow]Список ключевых слов пуст — совпадений не будет[/yellow]")
        save_state(seen)
        if write_latest:
            export_latest([])
        return []
    now = datetime.now(timezone.utc)
    candidates: list[dict[str, Any]] = []
    for post in load_raw_posts():
        guid = str(post.get("guid") or "").strip()
        if not guid or guid in seen:
            continue
        if not is_fresh(post, now):
            seen[guid] = utc_now_iso()
            continue
        candidates.append(post)

    matches: list[tuple[dict[str, Any], list[str]]] = []
    for post in candidates:
        matched = match_keywords(post, keywords) if keywords else []
        if matched:
            matches.append((post, matched))
        else:
            seen[str(post["guid"])] = utc_now_iso()

    console.print(
        f"[cyan]Фильтр[/cyan]: кандидатов {len(candidates)}, "
        f"совпадений {len(matches)}, окно {FRESHNESS_HOURS:g} ч"
    )

    records: list[dict[str, Any]] = []
    llm_matches: list[tuple[dict[str, Any], list[str]]] = []
    skipped_local = 0
    for post, matched in matches:
        guid = str(post["guid"])
        reason = local_reject_reason(post)
        if reason:
            records.append(build_skip_record(post, matched, reason))
            seen[guid] = utc_now_iso()
            skipped_local += 1
            console.print(f"[dim]Отсев[/dim]: {guid} → {reason}")
            continue
        llm_matches.append((post, matched))
    if skipped_local:
        console.print(f"[cyan]Отсев[/cyan]: локально пропущено {skipped_local} без LLM")

    if llm_matches:
        client = make_client()
        rates = fetch_fx_rates()
        for post, matched in llm_matches:
            guid = str(post["guid"])
            try:
                analysis = analyze_post(client, post, rates)
            except Exception as exc:  # noqa: BLE001
                fallback = build_fallback_record(post, matched, exc)
                records.append(fallback)
                seen[guid] = utc_now_iso()
                console.print(
                    f"[yellow]fallback без перевода[/yellow]: пост {guid} "
                    f"после всех повторов ({exc})"
                )
                continue
            record = build_record(post, matched, analysis)
            records.append(record)
            seen[guid] = utc_now_iso()
            console.print(
                f"[cyan]Разбор[/cyan]: {guid} → {record.get('deal_type')}, "
                f"is_offer={str(bool(record.get('is_offer'))).lower()}"
            )

    save_state(seen)
    if write_latest:
        export_latest(records)
    append_report(records)
    prune_report()
    notify_items = [record for record in records if should_notify(record)]
    skipped_records = [record for record in records if record not in notify_items]
    if skipped_records:
        skipped_types = ", ".join(
            f"{record.get('guid')}={record.get('deal_type')}"
            for record in skipped_records
        )
        allowed = ",".join(ALLOWED_DEAL_TYPES)
        console.print(
            f"[dim]Telegram[/dim]: пропущено {len(skipped_records)} "
            f"(ALLOWED_DEAL_TYPES={allowed}): {skipped_types}"
        )
    notify_matches(notify_items)
    console.print(
        f"[green]Готово[/green]: новых записей {len(records)}, "
        f"файлы в {RESULTS_DIR}"
    )
    return records
