# KamiScout

Лёгкий CLI-монитор RSS NodeSeek: сбор свежих постов, локальный фильтр по ключевым словам, перевод совпадений на русский, экспорт и уведомления в Telegram.

Источник ленты: [https://rss.nodeseek.com/](https://rss.nodeseek.com/). Старый адрес `https://www.nodeseek.com/rss.xml` только перенаправляет сюда; для автоматических запросов используйте канонический RSS-хост.

## Архитектура
1. `fetcher.py` — забирает RSS и дописывает новые записи в `results/raw_posts.jsonl` с дедупликацией по `guid` и ссылке. Записи старше `RAW_POSTS_RETENTION_HOURS` (по умолчанию 48 часов) удаляются.
2. `processor.py` — отбирает посты за окно `FRESHNESS_HOURS` (по умолчанию 24 часа) и по списку из `keywords.txt`.
3. Совпадения разбираются через OpenRouter: перевод, сленг NodeSeek, тип сделки, цена, гарантия, состав передачи и контакт.
4. Цена нормализуется в коде (`50 CNY (~$7 / ~613 ₽)`), курс берётся из открытого FX API. Если в объявлении две цены, например без гарантии и с гарантией, пересчитываются обе.
5. Новые совпадения дописываются в накопительный `results/report.csv` (`utf-8-sig`) с полями `deal_type`, `is_offer`, `price_ru`, `price_note_ru`, `warranty_ru`, `delivery_ru`, `contact_info`. Строки старше `REPORT_RETENTION_HOURS` (по умолчанию 120 часов) удаляются. `results/latest.json` хранит совпадения последнего прогона `run`.
6. Уже просмотренные `guid` хранятся в `results/state.json` 48 часов (`STATE_RETENTION_HOURS`), чтобы не переводить и не слать одно и то же повторно.
7. Если заданы `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID`, в Telegram уходит карточка: тип, заголовок, суть, цена, условия цены, гарантия, передача, связь, теги и ссылка. При `NOTIFY_OFFERS_ONLY=true` объявления `Куплю/Ищу` и пустые обсуждения сохраняются в архив, но в чат не отправляются.
8. Если OpenRouter не разобрал пост после всех повторов, в Telegram уходит запасная карточка с оригинальным заголовком, текстом из RSS и ссылкой. Такой `guid` помечается как увиденный, чтобы объявление не потерялось.

`keywords.txt` читается только программой и скрыт в `.cursorignore`. В репозиторий список не коммитьте: локально заполните файл сами, в GitHub Actions он собирается из секрета `KEYWORDS_LIST` (по одному слову на строку).

## Установка
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Заполните `.env` и `keywords.txt`.

## Запуск
Разовый прогон (ручной запуск и базовый цикл):
```bash
python main.py run
```

Локальный монитор с опросом каждые `POLL_INTERVAL_SEC` секунд (по умолчанию 60):
```bash
python main.py watch
```

В ленте NodeSeek обычно около 20 последних постов, это несколько минут истории. Поэтому `watch` нужен для полного локального покрытия, а `FRESHNESS_HOURS` фильтрует уже сохранённый архив `raw_posts.jsonl`.

## GitHub Actions
Workflow `.github/workflows/monitor.yml` рассчитан на публичный репозиторий: `results/` в git не коммитится. Состояние `state.json` хранится в приватном gist, уведомления уходят только в Telegram.

Запуск вручную и по cron каждые 10 минут. Чтобы не терять посты между снимками RSS, job вызывает `python main.py run` с `RUN_WINDOW_SEC=540`.

Перед первым запуском создайте приватный gist с файлом `state.json`:
```json
{"seen": {}}
```

Секреты репозитория:
- `OPENROUTER_API_KEY`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `KEYWORDS_LIST`
- `STATE_GIST_ID` — id приватного gist
- `STATE_GIST_TOKEN` — token с правом gist

Если gist пустой, первый прогон только запоминает текущие `guid` и ничего не шлёт в Telegram.

Расписание GitHub Actions может запаздывать. Для непрерывного мониторинга держите `watch` на своей машине или сервере.
