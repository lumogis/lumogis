# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""In-memory MetadataStore for the chat price check tests (LUM-1211).

It answers exactly the statements ``services.market_searches`` names, and those of
``conversations.replace_core_answer``, ``answer_is_streaming`` and ``is_on_path``; every other
statement goes to ``other``. It also answers the two reads of the privacy level. What the SQL
itself matches is proven in ``test_market_searches_live.py``.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager

from services import market_searches as m


class MarketMemoryStore:
    def __init__(self, other=None) -> None:
        self.other = other
        self.rows: dict[str, dict] = {}
        #: answer id -> {user_id, conversation_id, parent, content, status}
        self.answers: dict[str, dict] = {}
        self.titles: dict[str, str] = {}
        #: the household's privacy level and the member's own cap
        self.level = "allow_lookups"
        self.restriction = "inherit"

    def __getattr__(self, name):
        return getattr(self.other, name)

    @contextmanager
    def transaction(self):
        before = [{k: dict(v) for k, v in t.items()} for t in (self.rows, self.answers)]
        try:
            yield
        except Exception:
            self.rows, self.answers = before
            raise

    def add_answer(self, user_id, conversation_id=None, parent=None) -> str:
        answer_id = str(uuid.uuid4())
        self.answers[answer_id] = {
            "user_id": user_id,
            "conversation_id": conversation_id or str(uuid.uuid4()),
            "parent": parent,
            "content": "",
            "status": "complete",
        }
        return answer_id

    def _own(self, search_id, user_id, *states):
        row = self.rows.get(search_id)
        if row and row["user_id"] == user_id and (not states or row["state"] in states):
            return row
        return None

    def _open(self, user_id):
        return next(
            (r for r in self.rows.values() if r["user_id"] == user_id and r["state"] != "finished"),
            None,
        )

    def fetch_all(self, query, params=()):
        if query == m.MINE_SQL:
            return [dict(r) for r in self.rows.values() if r["user_id"] == params[0]]
        if query == m.IN_CHAT_SQL:
            chat, user_id = params
            return [
                dict(r)
                for r in self.rows.values()
                if (r["conversation_id"], r["user_id"]) == (chat, user_id)
                and r["state"] != "finished"
            ]
        if query.startswith("SELECT message_id, parent_message_id, seq, role, status"):
            chat, user_id = params
            return [
                {"message_id": i, "parent_message_id": a["parent"], "seq": seq}
                for seq, (i, a) in enumerate(self.answers.items())
                if (a["conversation_id"], a["user_id"]) == (chat, user_id)
            ]
        return self.other.fetch_all(query, params)

    def execute(self, query, params=None):
        if query == m.DELETE_SQL:
            if self._own(*params):
                del self.rows[params[0]]
        elif query.startswith("UPDATE web_conversations SET updated_at"):
            pass
        else:
            self.other.execute(query, params)

    def fetch_one(self, query, params=()):
        if query.startswith("SELECT value FROM app_settings") and params == ("privacy_mode",):
            return {"value": self.level}
        if query.startswith("SELECT restriction FROM privacy_user_settings"):
            return {"restriction": self.restriction}
        if query == m.CREATE_SQL:
            user_id, site, words, max_price, now, answer_id, owner = params
            answer = self.answers.get(answer_id)
            if not answer or answer["user_id"] != owner or self._open(user_id):
                return None
            search_id = str(uuid.uuid4())
            self.rows[search_id] = {
                "id": search_id,
                "user_id": user_id,
                "message_id": answer_id,
                "conversation_id": answer["conversation_id"],
                "site": site,
                "words": words,
                "max_price": max_price,
                "state": "waiting",
                "stop_wanted": False,
                "done": 0,
                "total": 0,
                "created_at": now,
                "alive_at": None,
                "finished_at": None,
            }
            return {"id": search_id}
        if query == m.ACTIVE_SQL:
            answer_id, _, user_id = params
            row = self._open(user_id)
            if row is None:
                return None
            chat = self.answers.get(answer_id, {}).get("conversation_id")
            return {
                **row,
                "title": self.titles.get(row["conversation_id"]),
                "same_chat": row["conversation_id"] == chat,
            }
        if query == m.MOVE_SQL:
            answer_id, owner, search_id, user_id = params
            row = self._own(search_id, user_id, "waiting", "running")
            answer = self.answers.get(answer_id)
            if not row or not answer or answer["user_id"] != owner:
                return None
            row.update(message_id=answer_id, conversation_id=answer["conversation_id"])
            return {"id": search_id}
        if query == m.TAKE_SQL:
            now, user_id, sites = params
            row = self._open(user_id)
            if (
                not row
                or row["state"] != "waiting"
                or row["stop_wanted"]
                or row["site"] not in sites
            ):
                return None
            row.update(state="running", alive_at=now)
            return dict(row)
        if query == m.ALIVE_SQL:
            now, done, total, search_id, user_id = params
            row = self._own(search_id, user_id, "running")
            if row is None:
                return None
            row.update(alive_at=now, done=done, total=total)
            return {"stop_wanted": row["stop_wanted"]}
        if query == m.RUNNING_SQL:
            row = self._own(*params, "running")
            return dict(row) if row else None
        ends = {
            m.FINISH_SQL: ("running", None),
            m.STOP_WAITING_SQL: ("waiting", None),
            m.END_WAITING_SQL: ("waiting", "created_at"),
            m.END_SILENT_SQL: ("running", "alive_at"),
        }
        if query in ends:
            state, column = ends[query]
            now, search_id, user_id, *cutoff = params
            row = self._own(search_id, user_id, state)
            if row is None or (column and row[column] > cutoff[0]):
                return None
            row.update(state="finished", finished_at=now)
            return {"message_id": row["message_id"]}
        if query == m.STOP_WANTED_SQL:
            row = self._own(*params, "waiting", "running")
            if row is None:
                return None
            row["stop_wanted"] = True
            return {"id": row["id"]}
        if query.startswith("UPDATE web_messages SET content"):
            content, home_model, _mark, message_id, user_id = params
            answer = self.answers.get(message_id)
            if not answer or answer["user_id"] != user_id or answer["status"] != "complete":
                return None
            answer["content"] = content
            answer["home_model"] = home_model
            return {"conversation_id": answer["conversation_id"]}
        if query.startswith("SELECT message_id, status, created_at FROM web_messages"):
            message_id, user_id = params
            answer = self.answers.get(message_id)
            if not answer or answer["user_id"] != user_id:
                return None
            return {"message_id": message_id, "status": answer["status"], "created_at": None}
        return self.other.fetch_one(query, params)
