from __future__ import annotations

import json
import sys

import httpx
from rich.console import Console

from config import HTTP_TIMEOUT, STATE_GIST_ID, STATE_GIST_TOKEN, STATE_PATH, USER_AGENT
from fetcher import ensure_results_dir
from processor import load_state, save_state

console = Console()
GIST_API = "https://api.github.com/gists"
STATE_FILENAME = "state.json"


def _headers() -> dict[str, str]:
    if not STATE_GIST_TOKEN:
        raise RuntimeError("STATE_GIST_TOKEN не задан")
    return {
        "Authorization": f"Bearer {STATE_GIST_TOKEN}",
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _require_gist_id() -> str:
    if not STATE_GIST_ID:
        raise RuntimeError("STATE_GIST_ID не задан")
    return STATE_GIST_ID


def _gist_file_content(client: httpx.Client, gist: dict) -> str:
    files = gist.get("files") or {}
    file_info = files.get(STATE_FILENAME)
    if not file_info:
        return ""
    if file_info.get("truncated"):
        raw_url = file_info.get("raw_url")
        if not raw_url:
            raise RuntimeError("Gist state.json обрезан и не имеет raw_url")
        raw = client.get(raw_url)
        raw.raise_for_status()
        return raw.text
    return str(file_info.get("content") or "")


def pull_state() -> None:
    gist_id = _require_gist_id()
    ensure_results_dir()
    with httpx.Client(timeout=HTTP_TIMEOUT, headers=_headers(), follow_redirects=True) as client:
        response = client.get(f"{GIST_API}/{gist_id}")
        response.raise_for_status()
        content = _gist_file_content(client, response.json()).strip()
    if not content:
        save_state({})
        console.print("[yellow]Gist пуст — состояние будет собрано заново[/yellow]")
        return
    payload = json.loads(content)
    STATE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    seen = load_state()
    console.print(f"[cyan]Gist[/cyan]: загружено guid {len(seen)}")


def push_state() -> None:
    gist_id = _require_gist_id()
    if not STATE_PATH.exists():
        save_state(load_state())
    content = STATE_PATH.read_text(encoding="utf-8")
    json.loads(content)
    body = {"files": {STATE_FILENAME: {"content": content}}}
    with httpx.Client(timeout=HTTP_TIMEOUT, headers=_headers()) as client:
        response = client.patch(f"{GIST_API}/{gist_id}", json=body)
        response.raise_for_status()
    console.print(f"[cyan]Gist[/cyan]: сохранено guid {len(load_state())}")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"pull", "push"}:
        raise SystemExit("usage: python state_sync.py pull|push")
    if sys.argv[1] == "pull":
        pull_state()
        return
    push_state()


if __name__ == "__main__":
    main()
