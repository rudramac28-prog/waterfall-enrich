"""Remembers every answer in a small SQLite file, so a second run is not charged again."""

import json
import sqlite3
import threading
import time

from .engine import Found

DAY = 86_400


class Cache:
    def __init__(self, path, days=90, clock=time.time):
        self._days = days
        self._clock = clock
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS answers (source TEXT, key TEXT, value TEXT, saved REAL, PRIMARY KEY (source, key))"
        )

    def get(self, source, key):
        """Returns (known, value). A known value can be None: we asked, and there was nothing."""
        with self._lock:
            row = self._db.execute(
                "SELECT value, saved FROM answers WHERE source = ? AND key = ?", (source, key)
            ).fetchone()
        if not row:
            return False, None
        # Someone who opted out stays opted out. Other answers go stale.
        if source != "opted_out" and self._clock() - row[1] > self._days * DAY:
            return False, None
        value = json.loads(row[0])
        if isinstance(value, dict):
            # Version 0.2 saved the address as "email".
            value = Found(value.get("value") or value["email"], value["check"])
        return True, value

    def put(self, source, key, value):
        text = json.dumps(vars(value) if isinstance(value, Found) else value)
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?)", (source, key, text, self._clock()))

    def forget(self, keys):
        with self._lock, self._db:
            self._db.executemany("DELETE FROM answers WHERE key = ?", [(key,) for key in keys])

    def close(self):
        self._db.close()
