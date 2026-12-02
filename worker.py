"""KCEX worker: track open signals every 5m and discover new ones every 30m."""

from __future__ import annotations

import argparse
import concurrent.futures
import signal
import sys
import threading
import time
from typing import Any

import config
from bot import run_scan
from kcex_client import KcexClient
from state_manager import load_state, save_state
from telegram_sender import send_message
from trade_tracker import monitor_tracked_signals

STOP = threading.Event()


def _handle_stop(_signum: int, _frame: Any) -> None:
    print("WORKER STOP REQUESTED")
    STOP.set()


def run_monitor_cycle() -> tuple[int, int]:
    """One monitoring pass; saves tracker state even when no Telegram event fires."""
    state = load_state()
    client = KcexClient()
    events, errors = monitor_tracked_signals(client, state, {}, send_message)
    save_state(state)
    print(
        f"MONITOR CYCLE COMPLETE | events={events} errors={errors} "
        f"open_trades={sum(item.get('status') == 'OPEN' and item.get('source', 'CONSENSUS') == 'CONSENSUS' for item in state.get('tracked_signals', []))}"
    )
    return events, errors


def _scan_job() -> tuple[int, int, int]:
    print("SCAN CYCLE START | interval=30m")
    result = run_scan(KcexClient())
    print(f"SCAN CYCLE FINISHED | result={result}")
    return result


def run_forever() -> None:
    """Run scans in a background thread so they never block 5m monitoring."""
    monitor_interval = max(30, int(config.MONITOR_INTERVAL_SECONDS))
    scan_interval = max(300, int(config.SCAN_INTERVAL_SECONDS))
    max_runtime = max(0, int(config.WORKER_MAX_RUNTIME_SECONDS))
    worker_started = time.monotonic()
    print(
        "KCEX WORKER ONLINE | "
        f"monitor={monitor_interval}s scan={scan_interval}s "
        f"max_runtime={max_runtime or 'unlimited'}s execution=READ_ONLY"
    )

    next_monitor = time.monotonic()
    next_scan = time.monotonic()
    scan_future: concurrent.futures.Future[tuple[int, int, int]] | None = None

    with concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="kcex-scan") as pool:
        while not STOP.is_set():
            now = time.monotonic()
            if max_runtime and now - worker_started >= max_runtime:
                print("WORKER MAX RUNTIME REACHED | graceful shutdown")
                STOP.set()
                break

            if scan_future is not None and scan_future.done():
                try:
                    scan_future.result()
                except Exception as exc:
                    print(f"SCAN CYCLE ERROR | {type(exc).__name__}: {exc}", file=sys.stderr)
                scan_future = None
                next_scan = max(next_scan + scan_interval, time.monotonic() + 1)

            if scan_future is None and now >= next_scan and not STOP.is_set():
                scan_future = pool.submit(_scan_job)

            if now >= next_monitor and not STOP.is_set():
                started = time.monotonic()
                try:
                    run_monitor_cycle()
                except Exception as exc:
                    print(
                        f"MONITOR CYCLE ERROR | {type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
                finished = time.monotonic()
                next_monitor += monitor_interval
                # Do not issue burst catch-up calls after a temporary API delay.
                if next_monitor <= finished:
                    next_monitor = finished + monitor_interval

            wait_for = max(0.2, min(2.0, next_monitor - time.monotonic()))
            STOP.wait(wait_for)

    print("KCEX WORKER STOPPED")


def main() -> int:
    parser = argparse.ArgumentParser(description="KCEX read-only signal tracker/worker")
    parser.add_argument(
        "--monitor-once", action="store_true",
        help="run one TP/SL monitoring cycle and exit (for scheduled runners)",
    )
    args = parser.parse_args()

    if args.monitor_once:
        try:
            _events, errors = run_monitor_cycle()
            return 1 if errors else 0
        except Exception as exc:
            print(f"MONITOR ONCE ERROR | {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    try:
        run_forever()
        return 0
    except KeyboardInterrupt:
        STOP.set()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
