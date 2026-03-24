from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta, timezone, tzinfo
from pathlib import Path
from typing import Dict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _load_dotenv(dotenv_path: Path) -> None:
    if not dotenv_path.exists():
        return

    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass(slots=True)
class Settings:
    telegram_bot_token: str
    timezone: tzinfo
    page_url: str
    data_dir: Path
    db_path: Path
    default_schedule_path: Path
    poll_interval_seconds: int
    notification_window_seconds: int
    request_timeout_seconds: int = 30


def load_settings(base_dir: Path | None = None) -> Settings:
    root = base_dir or Path.cwd()
    _load_dotenv(root / ".env")

    data_dir = Path(os.getenv("RASPISUKA_DATA_DIR", root / "data"))
    db_path = Path(os.getenv("RASPISUKA_DB_PATH", data_dir / "raspisuka.sqlite3"))
    default_schedule_path = Path(
        os.getenv("RASPISUKA_DEFAULT_SCHEDULE_PATH", data_dir / "default_schedule.json")
    )

    data_dir.mkdir(parents=True, exist_ok=True)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Не задан TELEGRAM_BOT_TOKEN")

    return Settings(
        telegram_bot_token=token,
        timezone=resolve_timezone(os.getenv("RASPISUKA_TIMEZONE", "Europe/Moscow")),
        page_url=os.getenv(
            "RASPISUKA_PAGE_URL",
            "https://kudrovoco2.gosuslugi.ru/glavnoe/rezhim-raboty/raspisanie-urokov/",
        ),
        data_dir=data_dir,
        db_path=db_path,
        default_schedule_path=default_schedule_path,
        poll_interval_seconds=int(os.getenv("RASPISUKA_POLL_INTERVAL_SECONDS", "30")),
        notification_window_seconds=int(os.getenv("RASPISUKA_NOTIFICATION_WINDOW_SECONDS", "59")),
    )


def resolve_timezone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == "Europe/Moscow":
            return timezone(timedelta(hours=3))
        raise


WEEKDAY_KEYS: Dict[int, str] = {
    0: "monday",
    1: "tuesday",
    2: "wednesday",
    3: "thursday",
    4: "friday",
    5: "saturday",
    6: "sunday",
}
