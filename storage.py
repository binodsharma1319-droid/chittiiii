"""Small persistent store for settings that must survive restarts:
which channels Chitti talks in, and its custom personality.

Uses SQLite by default (file in DATA_DIR). If DATABASE_URL is set it uses
Postgres instead, which is how settings survive on hosts with a throw-away
filesystem (Render's free plan). Chat messages are never stored here.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Iterable, Optional, Set

log = logging.getLogger("chitti.storage")

PERSONALITY_KEY = "personality"


class Storage:
    def __init__(self, data_dir: str = "data", database_url: str = "",
                 default_active: Iterable[str] = ()):
        self._lock = threading.RLock()
        self._url = database_url.strip()
        self._pg = self._url.startswith(("postgres://", "postgresql://"))
        self._sqlite: Optional[sqlite3.Connection] = None
        if self._pg:
            import psycopg  # noqa: F401  (fail early if the driver is missing)
            self.backend = "postgres"
        else:
            os.makedirs(data_dir, exist_ok=True)
            self.path = os.path.join(data_dir, "chitti.db")
            self._sqlite = sqlite3.connect(self.path, check_same_thread=False)
            self.backend = "sqlite"
        self._init_schema(default_active)

    # -- low level ---------------------------------------------------------
    @contextmanager
    def _cursor(self):
        with self._lock:
            if self._pg:
                import psycopg
                # Writes are rare, so a short-lived connection per operation is
                # simpler and survives database restarts.
                with psycopg.connect(self._url, autocommit=True, connect_timeout=10) as conn:
                    with conn.cursor() as cur:
                        yield cur
            else:
                cur = self._sqlite.cursor()
                try:
                    yield cur
                    self._sqlite.commit()
                except Exception:
                    self._sqlite.rollback()
                    raise
                finally:
                    cur.close()

    def _q(self, sql: str) -> str:
        return sql.replace("?", "%s") if self._pg else sql

    def _init_schema(self, default_active: Iterable[str]) -> None:
        with self._cursor() as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS chitti_settings "
                        "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            cur.execute("CREATE TABLE IF NOT EXISTS chitti_channels "
                        "(name TEXT PRIMARY KEY, active INTEGER NOT NULL)")
        if self.get_setting("initialized") is None:
            for ch in default_active:
                self.set_channel_active(ch, True)
            self.set_setting("initialized", "1")

    # -- settings ----------------------------------------------------------
    def get_setting(self, key: str) -> Optional[str]:
        with self._cursor() as cur:
            cur.execute(self._q("SELECT value FROM chitti_settings WHERE key = ?"), (key,))
            row = cur.fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self._cursor() as cur:
            cur.execute(self._q(
                "INSERT INTO chitti_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value"), (key, value))

    def delete_setting(self, key: str) -> None:
        with self._cursor() as cur:
            cur.execute(self._q("DELETE FROM chitti_settings WHERE key = ?"), (key,))

    # -- channels ----------------------------------------------------------
    def get_active_channels(self) -> Set[str]:
        with self._cursor() as cur:
            cur.execute("SELECT name FROM chitti_channels WHERE active = 1")
            return {r[0] for r in cur.fetchall()}

    def set_channel_active(self, channel: str, active: bool) -> None:
        with self._cursor() as cur:
            cur.execute(self._q(
                "INSERT INTO chitti_channels (name, active) VALUES (?, ?) "
                "ON CONFLICT (name) DO UPDATE SET active = excluded.active"),
                (channel.lower(), 1 if active else 0))

    # -- personality -------------------------------------------------------
    def get_personality(self) -> Optional[str]:
        return self.get_setting(PERSONALITY_KEY)

    def set_personality(self, text: str) -> None:
        self.set_setting(PERSONALITY_KEY, text)

    def clear_personality(self) -> None:
        self.delete_setting(PERSONALITY_KEY)

    def close(self) -> None:
        with self._lock:
            if self._sqlite is not None:
                self._sqlite.close()
                self._sqlite = None
