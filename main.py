from __future__ import annotations

import argparse
import time

from rich.console import Console

from config import POLL_INTERVAL_SEC, RUN_WINDOW_SEC
from fetcher import fetch_new_posts
from processor import export_latest, process_posts

console = Console()


def run_cycle(*, write_latest: bool = True) -> list:
    skipped_guids = fetch_new_posts()
    return process_posts(write_latest=write_latest, skipped_guids=skipped_guids)


def run_once(window_sec: int) -> None:
    if window_sec <= 0:
        run_cycle()
        return

    deadline = time.monotonic() + window_sec
    cycle = 0
    collected: list = []
    console.print(
        f"[cyan]Окно run[/cyan]: {window_sec} с, интервал {POLL_INTERVAL_SEC} с"
    )
    while True:
        cycle += 1
        console.print(f"[bold]Цикл {cycle}[/bold]")
        collected.extend(run_cycle(write_latest=False))
        remaining = deadline - time.monotonic()
        if remaining < POLL_INTERVAL_SEC:
            break
        time.sleep(POLL_INTERVAL_SEC)
    export_latest(collected)
    console.print(f"[green]Окно завершено[/green]: совпадений за прогон {len(collected)}")


def watch() -> None:
    console.print(
        f"[cyan]watch[/cyan]: интервал {POLL_INTERVAL_SEC} с. Остановка: Ctrl+C"
    )
    try:
        while True:
            run_cycle()
            time.sleep(POLL_INTERVAL_SEC)
    except KeyboardInterrupt:
        console.print("\n[dim]watch остановлен[/dim]")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="KamiScout: монитор RSS NodeSeek с фильтром и переводом"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="Разовый прогон или окно опроса для CI")
    run_parser.add_argument(
        "--window-sec",
        type=int,
        default=None,
        help="Длительность повторного опроса в секундах (по умолчанию RUN_WINDOW_SEC)",
    )

    sub.add_parser("watch", help="Локальный цикл с интервалом POLL_INTERVAL_SEC")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "run":
        window = RUN_WINDOW_SEC if args.window_sec is None else args.window_sec
        run_once(max(0, window))
        return
    if args.command == "watch":
        watch()
        return
    parser.error(f"Неизвестная команда: {args.command}")


if __name__ == "__main__":
    main()
