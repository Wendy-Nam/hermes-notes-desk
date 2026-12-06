"""Run enabled meeting connectors inside their operator-selected local time windows."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import re
import logging
import sqlite3
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import notes_engine as engine

DEFAULT_SCHEDULE = {"timezone": "Asia/Seoul", "start": "09:00", "end": "18:00", "interval_minutes": 30}


def validate_schedule(value):
    if not isinstance(value, dict) or value.keys() - DEFAULT_SCHEDULE.keys():
        raise ValueError("동기화 일정 입력값을 확인하세요.")
    result = {**DEFAULT_SCHEDULE, **value}
    try:
        ZoneInfo(result["timezone"])
    except (ValueError, KeyError, TypeError, ZoneInfoNotFoundError):
        raise ValueError("올바른 시간대를 선택하세요.") from None
    if not all(isinstance(result[k], str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", result[k])
               for k in ("start", "end")):
        raise ValueError("시작과 종료 시각을 24시간 표기로 입력하세요.")
    if type(result["interval_minutes"]) is not int or not 1 <= result["interval_minutes"] <= 1440:
        raise ValueError("동기화 간격은 1~1440분이어야 합니다.")
    return result


def in_window(schedule, now):
    local = now.astimezone(ZoneInfo(schedule["timezone"])).strftime("%H:%M")
    start, end = schedule["start"], schedule["end"]
    return start <= local < end if start < end else local >= start or local < end


def _reserve(row, now):
    if not row["enabled"] or not in_window(row["schedule"], now):
        return False
    engine.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(engine.STATE_DIR / "meeting-scheduling.db", timeout=5)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS runs(provider TEXT PRIMARY KEY, started INTEGER NOT NULL)")
        conn.execute("BEGIN IMMEDIATE")
        values = conn.execute("SELECT started FROM runs WHERE provider=?", (row["provider"],)).fetchone()
        stamp = int(now.timestamp())
        if values and stamp - values[0] < row["schedule"]["interval_minutes"] * 60:
            return False
        conn.execute("INSERT OR REPLACE INTO runs VALUES(?,?)", (row["provider"], stamp))
        return True


def run_due(now=None, provider=None):
    import meeting_sync
    now = now or datetime.now(timezone.utc)
    providers = (provider,) if provider else meeting_sync.PROVIDERS
    due = []
    for name in providers:
        config = meeting_sync._load(name)
        if _reserve({"provider": name, **config}, now):
            due.append(name)
    if not due:
        return []
    if len(due) == 1:
        return [meeting_sync.run_sync(due[0])]
    with ThreadPoolExecutor(max_workers=len(due)) as pool:
        return list(pool.map(meeting_sync.run_sync, due))


def _watch_provider(provider):
    while True:
        try:
            run_due(provider=provider)
        except Exception:
            logging.getLogger(__name__).exception("Meeting sync tick failed for %s", provider)
        time.sleep(max(1, 60 - time.time() % 60))


def watch():
    import meeting_sync
    workers = [threading.Thread(target=_watch_provider, args=(name,), daemon=True)
               for name in meeting_sync.PROVIDERS]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()


if __name__ == "__main__":
    import meeting_sync
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=meeting_sync.PROVIDERS)
    parser.add_argument("--watch", action="store_true")
    options = parser.parse_args()
    if options.watch:
        _watch_provider(options.provider) if options.provider else watch()
    else:
        run_due(provider=options.provider)
