# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""In-memory MetadataStore for the reminder tests (LUM-1143).

It answers exactly the statements ``services.reminders`` names, and nothing else; what
the SQL itself matches is proven in ``integration/test_reminders_live.py``.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from datetime import timezone

from services import reminders as r


class RemindersMemoryStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}
        self.zones: dict[str, str] = {}  # saved notification zones
        self.disabled: set[str] = set()

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        pass

    @contextmanager
    def transaction(self):
        yield

    def _own(self, rid, user_id):
        row = self.rows.get(rid)
        return row if row and row["user_id"] == user_id else None

    def execute(self, query, params=None):
        self.fetch_one(query, params)

    def fetch_all(self, query, params=()):
        if query == r.LIST_SQL:
            return [dict(x) for x in self.rows.values() if x["user_id"] == params[0]]
        if query == r.DUE_SQL:
            now = params[0]
            hit = [
                dict(x)
                for x in self.rows.values()
                if x["user_id"] not in self.disabled
                and any(x[k] is not None and x[k] <= now for k in ("next_at", "snoozed_until"))
            ]
            return sorted(
                hit,
                key=lambda x: min(filter(None, (x["next_at"], x["snoozed_until"]))),
            )
        return []

    def fetch_one(self, query, params=()):
        if query == r.GET_SQL:
            row = self._own(*params)
            return dict(row) if row else None
        if query == r.INSERT_SQL:
            keys = ("id", "user_id", "text", "start_date", "at_time", "timezone")
            keys += ("repeat", "every", "weekdays", "next_at")
            row = dict(zip(keys, params))
            if row["id"] in self.rows:
                return None
            row.update(paused=False, due_at=None, snoozed_until=None)
            row["created_at"] = datetime.now(timezone.utc)
            self.rows[row["id"]] = row
            return {"id": row["id"]}
        if query == r.CHANGE_SQL:
            *values, next_at, rid, user_id = params
            row = self._own(rid, user_id)
            if not row:
                return None
            keys = ("text", "start_date", "at_time", "timezone", "repeat", "every", "weekdays")
            row.update(zip(keys, values))
            row.update(next_at=None if row["paused"] else next_at, due_at=None, snoozed_until=None)
            return {"id": rid}
        if query == r.PAUSE_SQL:
            row = self._own(*params)
            if row:
                row.update(paused=True, next_at=None, due_at=None, snoozed_until=None)
            return None
        if query == r.RESUME_SQL:
            row = self._own(params[1], params[2])
            if row and row["paused"]:
                row.update(paused=False, next_at=params[0])
            return None
        if query == r.DONE_ONCE_SQL:
            row = self._own(*params)
            if row and row["repeat"] == "none" and row["due_at"] is not None:
                del self.rows[params[0]]
                return {"id": params[0]}
            return None
        if query == r.DONE_SQL:
            row = self._own(*params)
            if row and row["due_at"] is not None:
                row.update(due_at=None, snoozed_until=None)
            return None
        if query == r.SNOOZE_SQL:
            row = self._own(params[1], params[2])
            if row and row["due_at"] is not None and row["snoozed_until"] is None:
                row["snoozed_until"] = params[0]
                return {"id": params[1]}
            return None
        if query == r.DELETE_SQL:
            if not self._own(*params):
                return None
            del self.rows[params[0]]
            return {"id": params[0]}
        if query == r.FLIP_SQL:
            due, next_at, snooze, rid, user_id, seen_next, seen_snooze = params
            row = self._own(rid, user_id)
            if not row or row["next_at"] != seen_next or row["snoozed_until"] != seen_snooze:
                return None
            row.update(due_at=due, next_at=next_at, snoozed_until=snooze)
            return {"id": rid}
        if "notification_user_settings" in query:
            zone = self.zones.get(params[0])
            return {"timezone": zone} if zone else None
        return None
