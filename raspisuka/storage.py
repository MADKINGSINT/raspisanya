from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from raspisuka.models import UserSettings


class Storage:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    chat_id INTEGER PRIMARY KEY,
                    class_name TEXT NOT NULL,
                    subgroup INTEGER NULL,
                    notifications_enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS sent_notifications (
                    chat_id INTEGER NOT NULL,
                    schedule_date TEXT NOT NULL,
                    lesson_number INTEGER NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (chat_id, schedule_date, lesson_number)
                );
                """
            )

    def upsert_user(self, chat_id: int, class_name: str, subgroup: int | None = None) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO users (chat_id, class_name, subgroup, notifications_enabled)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(chat_id) DO UPDATE SET
                    class_name = excluded.class_name,
                    subgroup = excluded.subgroup,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (chat_id, class_name, subgroup),
            )

    def set_subgroup(self, chat_id: int, subgroup: int | None) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE users
                SET subgroup = ?, updated_at = CURRENT_TIMESTAMP
                WHERE chat_id = ?
                """,
                (subgroup, chat_id),
            )

    def set_notifications_enabled(self, chat_id: int, enabled: bool) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE users
                SET notifications_enabled = ?, updated_at = CURRENT_TIMESTAMP
                WHERE chat_id = ?
                """,
                (1 if enabled else 0, chat_id),
            )

    def get_user(self, chat_id: int) -> UserSettings | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT chat_id, class_name, subgroup, notifications_enabled
                FROM users
                WHERE chat_id = ?
                """,
                (chat_id,),
            ).fetchone()
        if not row:
            return None
        return UserSettings(
            chat_id=row["chat_id"],
            class_name=row["class_name"],
            subgroup=row["subgroup"],
            notifications_enabled=bool(row["notifications_enabled"]),
        )

    def get_active_users(self) -> list[UserSettings]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT chat_id, class_name, subgroup, notifications_enabled
                FROM users
                WHERE notifications_enabled = 1
                """
            ).fetchall()
        return [
            UserSettings(
                chat_id=row["chat_id"],
                class_name=row["class_name"],
                subgroup=row["subgroup"],
                notifications_enabled=bool(row["notifications_enabled"]),
            )
            for row in rows
        ]

    def was_notification_sent(self, chat_id: int, schedule_date: date, lesson_number: int) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM sent_notifications
                WHERE chat_id = ? AND schedule_date = ? AND lesson_number = ?
                """,
                (chat_id, schedule_date.isoformat(), lesson_number),
            ).fetchone()
        return row is not None

    def mark_notification_sent(self, chat_id: int, schedule_date: date, lesson_number: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO sent_notifications (chat_id, schedule_date, lesson_number)
                VALUES (?, ?, ?)
                """,
                (chat_id, schedule_date.isoformat(), lesson_number),
            )
