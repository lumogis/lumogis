# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""In-memory MetadataStore for Phase-``5`` capture tests (**5B–5G**).

Understands the SQL emitted by ``services.captures`` and
``services.capture_recall``.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from contextlib import contextmanager
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Any


def _now() -> datetime:
    return datetime.now(timezone.utc)


#: Columns the ``set_captures_updated_at`` trigger fires on. Migration 097 also ignores
#: ticks in ``text``; this fake does not model that (the live tests do).
_CONTENT_COLUMNS = ("title", "text", "url", "tags", "capture_type")


class CapturesMemoryMetadataStore:
    """Minimal fake: ``captures`` + optional ``capture_attachments`` / ``capture_transcripts``.

    Household copies of a note are ``notes`` rows with ``published_from``.
    """

    def __init__(self) -> None:
        self.captures: dict[str, dict[str, Any]] = {}
        self._by_client: dict[tuple[str, str], str] = {}
        self.attachments: dict[str, dict[str, Any]] = {}
        self.transcripts: dict[str, dict[str, Any]] = {}
        self.notes: dict[str, dict[str, Any]] = {}
        self.app_settings: dict[str, str] = {}
        self.audit_log: list[dict[str, Any]] = []
        #: Open ``transaction()`` blocks, and every ``FOR UPDATE`` taken inside one.
        self.tx_depth = 0
        self.row_locks: list[str] = []
        #: ``ON CONFLICT … DO NOTHING`` inserts that found a duplicate and returned ``None``.
        self.conflicts: list[str] = []
        #: "Learn from this note": the job queue and the few entry tables it touches.
        #: What the real SQL matches is proven in ``test_note_learn_live.py``.
        self.jobs: dict[int, dict[str, Any]] = {}
        self.entities: dict[str, dict[str, Any]] = {}  # id -> {user_id}
        self.relations: list[dict[str, Any]] = []
        self.typed_linked: set[str] = set()
        self.user_shared: set[str] = set()
        self.tombstones: list[str] = []
        self.statements: list[str] = []

    def ping(self) -> bool:
        return True

    # ── capture_links (LUM-1102) ──────────────────────────────────────
    # Rows are plain dicts in ``self.links`` (seed them to test what the detail shows).
    # The unit tests that use this store never read pages; the SQL semantics (the search
    # arm, the reconcile, ON CONFLICT, the CHECKs) are proven in the integration lane.

    def _links_of(self, capture_id: str, user_id: str) -> list[dict]:
        rows = [
            r
            for r in getattr(self, "links", [])
            if str(r["capture_id"]) == str(capture_id) and r["user_id"] == user_id
        ]
        return sorted(rows, key=lambda r: r["position"])

    def execute(self, query: str, params: tuple | None = None) -> None:
        q = " ".join(query.split())
        p = params or ()
        self.statements.append(q)
        if "capture_links" in q:
            if q.startswith("UPDATE capture_links SET recall_state = 'catching_up'"):
                for r in self._links_of(str(p[0]), str(p[1])):
                    r["recall_state"] = "catching_up"
            return
        if q.startswith("UPDATE captures SET"):
            self._update_capture(q, p)
            return
        if q == "SET LOCAL lock_timeout = '5s'":
            return
        if q.startswith("DELETE FROM entity_relations WHERE evidence_type = 'NOTE'"):
            self._drop_relations(evidence_type="NOTE", evidence_id=p[0], user_id=p[1])
            return
        if q.startswith("DELETE FROM entity_relations WHERE evidence_type = %s"):
            self._drop_relations(
                evidence_type=p[0], evidence_id=p[1], user_id=p[2], sources=set(p[3])
            )
            return
        if q.startswith(
            ("DELETE FROM entity_edges", "UPDATE sessions SET entity_ids", "DELETE FROM entity_me")
        ):
            return
        if q.startswith("DELETE FROM entities WHERE entity_id = %s AND user_id = %s"):
            self.entities.pop(str(p[0]), None)
            self.relations[:] = [r for r in self.relations if r["source_id"] != str(p[0])]
            return
        if q.startswith("INSERT INTO entity_deletions"):
            self.tombstones.append(str(p[0]))
            return
        if q.startswith("DELETE FROM notes WHERE note_id = %s::uuid AND user_id = %s"):
            assert "scope = 'personal' AND published_from IS NULL" in q
            nid = str(p[0])
            if self._personal_note(nid, str(p[1])) is None:
                return
            del self.notes[nid]
            # FKs: copies cascade on ``published_from``; captures.note_id SET NULL.
            for key, row in list(self.notes.items()):
                if str(row.get("published_from")) == nid:
                    del self.notes[key]
            for cap in self.captures.values():
                if str(cap.get("note_id")) == nid:
                    cap["note_id"] = None
            return
        if q.startswith("UPDATE notes SET text = '' WHERE published_from = %s::uuid"):
            src, user_id = str(p[0]), str(p[1])
            for row in self.notes.values():
                if str(row.get("published_from")) == src and row["user_id"] == user_id:
                    row["text"] = ""
            return
        if "DELETE FROM captures" in q:
            cap_id, user_id = str(p[0]), str(p[1])
            if cap_id in self.captures and self.captures[cap_id]["user_id"] == user_id:
                self._purge_capture(cap_id)
            return
        if "DELETE FROM capture_attachments" in q:
            att_id, cap_id, user_id = str(p[0]), str(p[1]), str(p[2])
            row = self.attachments.get(att_id)
            if row and str(row["capture_id"]) == cap_id and str(row["user_id"]) == user_id:
                del self.attachments[att_id]
            return
        if q.startswith("UPDATE capture_transcripts SET"):
            (
                provider,
                model,
                transcript_text,
                transcript_status,
                language,
                confidence,
                error,
                tr_id,
                uid,
            ) = p
            tr_id, uid = str(tr_id), str(uid)
            row = self.transcripts.get(tr_id)
            if row and str(row["user_id"]) == uid:
                row["provider"] = provider
                row["model"] = model
                row["transcript_text"] = transcript_text
                row["transcript_status"] = transcript_status
                row["language"] = language
                row["confidence"] = confidence
                row["error"] = error
                row["updated_at"] = _now()
            return
        if q.startswith("UPDATE notes SET text ="):
            assert "scope = 'personal' AND published_from IS NULL" in q
            text, nid, user_id = p
            row = self._personal_note(str(nid), str(user_id))
            if row:
                row["text"] = text
                row["updated_at"] = _now()
            return
        ql = q.lower()
        if "insert into app_settings" in ql and "on conflict" in ql:
            key, value = str(p[0]), str(p[1])
            self.app_settings[key] = value
            return
        raise NotImplementedError(f"CapturesMemoryMetadataStore.execute not implemented: {q[:80]}")

    def _update_capture(self, q: str, p: tuple) -> None:
        """Apply any ``UPDATE captures SET a = …, b = … WHERE id AND user_id``."""
        if q.endswith("WHERE note_id::text = %s AND user_id = %s AND share_when_ready"):
            for row in self.captures.values():
                if (str(row.get("note_id")), row["user_id"]) == (str(p[0]), p[1]):
                    row["share_when_ready"] = False
            return
        sets = q[len("UPDATE captures SET ") : q.index(" WHERE ")]
        assert q.endswith("WHERE id = %s::uuid AND user_id = %s"), q
        values = list(p[:-2])
        row = self.captures.get(str(p[-2]))
        changes: dict[str, Any] = {}
        for item in re.split(r", (?=[a-z_]+ = )", sets):
            column, expr = item.split(" = ", 1)
            if expr == "%s":
                value = values.pop(0)
            elif expr == "%s::uuid":
                value = uuid.UUID(str(values.pop(0)))
            elif expr == "now()":
                value = _now()
            elif expr == "CASE WHEN %s THEN now() ELSE NULL END":
                value = _now() if values.pop(0) else None
            elif expr == "now() + (%s * interval '1 second')":
                value = _now() + timedelta(seconds=float(values.pop(0)))
            elif expr in ("TRUE", "FALSE"):
                value = expr == "TRUE"
            elif expr in ("NULL", "0"):
                value = None if expr == "NULL" else 0
            else:
                assert expr.startswith("'") and expr.endswith("'"), expr
                value = expr[1:-1]
            changes[column] = value
        assert not values, q
        if row is None or row["user_id"] != str(p[-1]):
            return
        content_changed = any(c in changes and changes[c] != row[c] for c in _CONTENT_COLUMNS)
        row.update(changes)
        if content_changed:
            row["updated_at"] = _now()

    def _listed(self, q: str, p: tuple) -> list[dict]:
        """The list/count ``WHERE``: owner, optional statuses, optional search words.

        The search is a plain substring match so unit tests can call it; what
        Postgres really matches is proven in the live tests.
        """
        values = list(p)
        uid = str(values.pop(0))
        statuses = list(values.pop(0)) if "c.status = ANY(%s)" in q else None
        needle = None
        if "ILIKE" in q:
            # ``%word%`` with LIKE escapes: take the anchors and the escapes off.
            needle = re.sub(r"\\(.)", r"\1", values[0][1:-1]).lower()

        def matches(row: dict) -> bool:
            if needle is None:
                return True
            words = [row.get("title"), row.get("text"), row.get("url")]
            words += [
                t.get("transcript_text")
                for t in self.transcripts.values()
                if str(t["capture_id"]) == str(row["id"]) and t["transcript_status"] == "complete"
            ]
            return any(needle in (w or "").lower() for w in words)

        return [
            dict(r)
            for r in self.captures.values()
            if r["user_id"] == uid and (statuses is None or r["status"] in statuses) and matches(r)
        ]

    def _personal_note(self, note_id: str, user_id: str) -> dict[str, Any] | None:
        row = self.notes.get(note_id)
        if row is None or row["user_id"] != user_id:
            return None
        if row["scope"] != "personal" or row.get("published_from") is not None:
            return None
        return row

    def add_mention(
        self, entity_id: str, *, user_id: str, evidence_type: str, evidence_id: str
    ) -> None:
        self.entities.setdefault(entity_id, {"user_id": user_id})
        row = {
            "source_id": entity_id,
            "user_id": user_id,
            "evidence_type": evidence_type,
            "evidence_id": evidence_id,
        }
        if row not in self.relations:
            self.relations.append(row)

    def _relations_of(self, *, evidence_type: str, evidence_id: str, user_id: str) -> list[dict]:
        wanted = (evidence_type, str(evidence_id), str(user_id))
        return [
            r
            for r in self.relations
            if (r["evidence_type"], r["evidence_id"], r["user_id"]) == wanted
        ]

    def _drop_relations(self, *, evidence_type, evidence_id, user_id, sources=None) -> None:
        gone = [
            r
            for r in self._relations_of(
                evidence_type=evidence_type, evidence_id=evidence_id, user_id=user_id
            )
            if sources is None or r["source_id"] in sources
        ]
        self.relations[:] = [r for r in self.relations if r not in gone]

    def _orphans(self, q: str, p: tuple) -> list[dict]:
        # Params: user_id, evidence_id, evidence_type, user_id, user_id, evidence_id, type.
        user_id, evidence_id, kind = str(p[0]), str(p[1]), str(p[2])
        out = []
        for entity_id, row in self.entities.items():
            mine = [r for r in self.relations if r["source_id"] == entity_id]
            here = [(r["evidence_type"], r["evidence_id"]) == (kind, evidence_id) for r in mine]
            if row["user_id"] != user_id or not mine or not all(here):
                continue
            if entity_id in self.user_shared:
                continue
            if "FROM entity_edges ee" in q and entity_id in self.typed_linked:
                continue
            out.append({"entity_id": entity_id})
        return out

    def _purge_capture(self, cap_id: str) -> None:
        self.captures.pop(cap_id, None)
        for k, v in list(self._by_client.items()):
            if v == cap_id:
                del self._by_client[k]
        for aid, row in list(self.attachments.items()):
            if str(row["capture_id"]) == cap_id:
                del self.attachments[aid]
        for tid, row in list(self.transcripts.items()):
            if str(row["capture_id"]) == cap_id:
                del self.transcripts[tid]

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        q = " ".join(query.split())
        p = params or ()
        qn = re.sub(r"%s::uuid", "%s", q, flags=re.IGNORECASE)
        self.statements.append(q)

        if qn.endswith("FOR UPDATE"):
            assert self.tx_depth > 0, "FOR UPDATE outside a transaction locks nothing"
            self.row_locks.append(str(p[0]))

        if q.startswith("SELECT c.*, j.status AS learn_job_status FROM captures c"):
            assert "AND j.kind = 'note_learn' AND j.user_id = c.user_id" in q
            r = self.captures.get(str(p[0]))
            if r is None or r["user_id"] != str(p[1]):
                return None
            assert "AND j.payload->>'capture_id' = c.id::text" in q
            job = self.jobs.get(r.get("learn_job_id"))
            if job and (
                (job["kind"], job["user_id"]) != ("note_learn", r["user_id"])
                or job["payload"].get("capture_id") != str(r["id"])
            ):
                job = None
            return {**r, "learn_job_status": job["status"] if job else None}

        if "capture_links" in q and q.startswith("SELECT 1 AS x FROM capture_links"):
            return {"x": 1} if self._links_of(str(p[0]), str(p[1])) else None

        if q.startswith("SELECT EXISTS (SELECT 1 FROM user_batch_jobs"):
            hit = any(
                j["user_id"] == str(p[0])
                and j["kind"] == "note_links"
                and j["payload"]["capture_id"] == str(p[1])
                and j["status"] in ("pending", "running")
                for j in self.jobs.values()
            )
            return {"p": hit}

        if q.startswith("UPDATE user_batch_jobs SET run_after"):
            return None  # nothing pending to push back; the caller enqueues

        if q.startswith("SELECT 1 AS x FROM user_batch_jobs WHERE user_id = %s"):
            hit = any(
                j["user_id"] == str(p[0])
                and j["kind"] == "note_learn"
                and j["payload"]["capture_id"] == str(p[1])
                and j["status"] in ("pending", "running")
                for j in self.jobs.values()
            )
            return {"x": 1} if hit else None

        if q.startswith("INSERT INTO user_batch_jobs"):
            job_id = len(self.jobs) + 1
            self.jobs[job_id] = {
                "user_id": str(p[0]),
                "kind": p[1],
                "payload": json.loads(p[2]),
                "status": "pending",
            }
            return {"id": job_id}

        if q.startswith("SELECT coalesce(captured_at, created_at) AS reference_time"):
            r = self.captures.get(str(p[0]))
            if r is None or r["user_id"] != str(p[1]):
                return None
            return {"reference_time": r["captured_at"] or r["created_at"]}

        if "pg_advisory_xact_lock" in q:
            assert self.tx_depth > 0
            return {}

        if qn.startswith("SELECT entity_id FROM entities WHERE entity_id = %s AND user_id = %s"):
            row = self.entities.get(str(p[0]))
            return {"entity_id": str(p[0])} if row and row["user_id"] == str(p[1]) else None

        if q.startswith("SELECT 1 AS x FROM entities WHERE entity_id = %s OR published_from = %s"):
            return None

        if qn == "SELECT in_chat FROM captures WHERE id = %s AND user_id = %s FOR UPDATE":
            r = self.captures.get(str(p[0]))
            if r is None or r["user_id"] != str(p[1]):
                return None
            return {"in_chat": r["in_chat"]}

        if qn == "SELECT 1 AS x FROM captures WHERE note_id = %s AND in_chat = FALSE LIMIT 1":
            hit = any(
                str(r.get("note_id")) == str(p[0]) and not r["in_chat"]
                for r in self.captures.values()
            )
            return {"x": 1} if hit else None

        if qn == "SELECT COUNT(*) AS c FROM captures WHERE user_id = %s AND older_note_offer":
            n = sum(
                1
                for r in self.captures.values()
                if r["user_id"] == str(p[0]) and r["older_note_offer"]
            )
            return {"c": n}

        if q.startswith("DELETE FROM notes WHERE published_from = %s AND scope = %s"):
            for key, row in list(self.notes.items()):
                if str(row.get("published_from")) == str(p[0]) and row["scope"] == p[1]:
                    del self.notes[key]
                    return {"note_id": row["note_id"]}
            return None

        if qn.startswith("SELECT text FROM notes WHERE note_id = %s AND user_id = %s"):
            assert "scope = 'personal' AND published_from IS NULL" in q
            row = self._personal_note(str(p[0]), str(p[1]))
            return {"text": row["text"]} if row else None

        if q.startswith("INSERT INTO audit_log"):
            self.audit_log.append(
                {
                    "user_id": p[0],
                    "action_name": p[1],
                    "input_summary": p[4],
                    "result_summary": p[5],
                }
            )
            return {"id": len(self.audit_log)}

        if "INSERT INTO notes" in q and "RETURNING" in q:
            assert "VALUES (%s, %s, 'lumogis_web_capture', 'personal')" in q
            text, uid = p
            source, scope = "lumogis_web_capture", "personal"
            nid = str(uuid.uuid4())
            now = _now()
            self.notes[nid] = {
                "note_id": uuid.UUID(nid),
                "text": text,
                "user_id": str(uid),
                "source": source,
                "scope": scope,
                "created_at": now,
                "updated_at": now,
            }
            return {"note_id": self.notes[nid]["note_id"]}

        if "INSERT INTO captures" in q and "RETURNING" in q:
            user_id, cap_type, title, text, url, client_id, tags = (
                str(p[0]),
                str(p[1]),
                p[2],
                p[3],
                p[4],
                p[5],
                p[6],
            )
            if "ON CONFLICT" in q and client_id and (user_id, str(client_id)) in self._by_client:
                self.conflicts.append("captures")
                return None
            cid = str(uuid.uuid4())
            row = {
                "id": uuid.UUID(cid),
                "user_id": user_id,
                "status": "indexed",
                "in_chat": True,
                "recall_state": "catching_up",
                "recall_attempts": 0,
                "recall_next_at": _now(),
                "recall_error": None,
                "older_note_offer": False,
                "pinned_at": None,
                "learned_at": None,
                "learned_hash": None,
                "learn_state": None,
                "learn_job_id": None,
                "capture_type": cap_type,
                "title": title,
                "text": text,
                "url": url,
                "local_client_id": client_id,
                "note_id": None,
                "source_channel": "lumogis_web",
                "tags": tags,
                "last_error": None,
                "captured_at": None,
                "synced_at": None,
                "indexed_at": _now(),
                "created_at": _now(),
                "updated_at": _now(),
            }
            self.captures[cid] = row
            if client_id:
                self._by_client[(user_id, str(client_id))] = cid
            return {"id": row["id"], "status": "indexed"}

        if "FROM captures WHERE user_id = %s AND local_client_id = %s" in q:
            user_id, lc = str(p[0]), str(p[1])
            cap_id = self._by_client.get((user_id, lc))
            if cap_id is None:
                return None
            r = self.captures[cap_id]
            return dict(r)

        if "SELECT * FROM captures WHERE id = %s AND user_id = %s" in qn:
            cap_id, user_id = str(p[0]), str(p[1])
            r = self.captures.get(cap_id)
            if r is None or r["user_id"] != user_id:
                return None
            return dict(r)

        if "SELECT status FROM captures WHERE id = %s AND user_id = %s" in qn:
            cap_id, user_id = str(p[0]), str(p[1])
            r = self.captures.get(cap_id)
            if r is None or r["user_id"] != user_id:
                return None
            return {"status": r["status"]}

        if "SELECT COUNT(*) AS c FROM captures c WHERE c.user_id = %s" in q:
            return {"c": len(self._listed(q, p))}

        if "INSERT INTO capture_attachments" in q and "RETURNING" in q:
            (
                att_id,
                cap_id,
                uid,
                att_type,
                storage_key,
                orig_fn,
                mime,
                size_b,
                _sha,
                lc_att,
            ) = p
            att_id, cap_id, uid = str(att_id), str(cap_id), str(uid)
            if "ON CONFLICT" in q and lc_att:
                for a in self.attachments.values():
                    if (
                        str(a["user_id"]) == uid
                        and str(a["capture_id"]) == cap_id
                        and (a.get("client_attachment_id") or "") == str(lc_att)
                    ):
                        self.conflicts.append("capture_attachments")
                        return None
            created = _now()
            row = {
                "id": uuid.UUID(att_id),
                "capture_id": uuid.UUID(cap_id),
                "user_id": uid,
                "attachment_type": att_type,
                "storage_key": storage_key,
                "original_filename": orig_fn,
                "mime_type": mime,
                "size_bytes": int(size_b),
                "sha256": _sha,
                "processing_status": "stored",
                "client_attachment_id": lc_att,
                "created_at": created,
            }
            self.attachments[att_id] = row
            return {
                "id": row["id"],
                "attachment_type": att_type,
                "mime_type": mime,
                "size_bytes": int(size_b),
                "original_filename": orig_fn,
                "processing_status": "stored",
                "created_at": created,
            }

        if (
            "processing_status, created_at FROM capture_attachments" in q
            and "client_attachment_id = %s" in qn
        ):
            user_id, cap_id, lc = str(p[0]), str(p[1]), str(p[2])
            for a in self.attachments.values():
                if (
                    str(a["user_id"]) == user_id
                    and str(a["capture_id"]) == cap_id
                    and (a.get("client_attachment_id") or "") == lc
                ):
                    return dict(a)
            return None

        if "SELECT storage_key, mime_type, original_filename FROM capture_attachments" in q:
            att_id, cap_id, user_id = str(p[0]), str(p[1]), str(p[2])
            a = self.attachments.get(att_id)
            if a is None or str(a["capture_id"]) != cap_id or str(a["user_id"]) != user_id:
                return None
            return {
                "storage_key": a["storage_key"],
                "mime_type": a["mime_type"],
                "original_filename": a.get("original_filename"),
            }

        if (
            "SELECT storage_key, attachment_type FROM capture_attachments" in q
            and "WHERE id = %s" in qn
        ):
            att_id, cap_id, user_id = str(p[0]), str(p[1]), str(p[2])
            a = self.attachments.get(att_id)
            if a is None or str(a["capture_id"]) != cap_id or str(a["user_id"]) != user_id:
                return None
            return {"storage_key": a["storage_key"], "attachment_type": a["attachment_type"]}

        if (
            "processing_status, size_bytes, created_at FROM capture_attachments "
            "WHERE id = %s AND capture_id = %s AND user_id = %s" in qn
        ):
            att_id, cap_id, user_id = str(p[0]), str(p[1]), str(p[2])
            a = self.attachments.get(att_id)
            if a is None or str(a["capture_id"]) != cap_id or str(a["user_id"]) != user_id:
                return None
            return dict(a)

        if qn.startswith(
            "SELECT 1 AS x FROM capture_attachments WHERE id = %s AND capture_id = %s"
        ):
            a = self.attachments.get(str(p[0]))
            if a is None or str(a["capture_id"]) != str(p[1]) or str(a["user_id"]) != str(p[2]):
                return None
            return {"x": 1}

        if (
            "FROM capture_transcripts WHERE attachment_id = %s AND capture_id = %s "
            "AND user_id = %s ORDER BY created_at DESC LIMIT 1" in qn
        ):
            aid, cid, uid = str(p[0]), str(p[1]), str(p[2])
            rows = [
                dict(t)
                for t in self.transcripts.values()
                if str(t["attachment_id"]) == aid
                and str(t["capture_id"]) == cid
                and str(t["user_id"]) == uid
            ]
            if not rows:
                return None
            rows.sort(key=lambda r: r["created_at"], reverse=True)
            return dict(rows[0])

        if "INSERT INTO capture_transcripts" in q and "RETURNING" in q:
            (
                cap_id,
                att_id,
                uid,
                provider,
                model,
                text,
                status_t,
                language,
                conf,
                err,
            ) = p
            cap_id, att_id, uid = str(cap_id), str(att_id), str(uid)
            tid = str(uuid.uuid4())
            now = _now()
            row = {
                "id": uuid.UUID(tid),
                "capture_id": uuid.UUID(cap_id),
                "attachment_id": uuid.UUID(att_id),
                "user_id": uid,
                "provider": provider,
                "model": model,
                "transcript_text": text,
                "transcript_status": status_t,
                "transcript_provenance": "server_stt",
                "language": language,
                "confidence": conf,
                "error": err,
                "created_at": now,
                "updated_at": now,
            }
            self.transcripts[tid] = row
            return {
                "id": row["id"],
                "attachment_id": row["attachment_id"],
                "transcript_status": status_t,
                "transcript_text": text,
                "transcript_provenance": "server_stt",
                "language": language,
                "confidence": conf,
                "created_at": now,
                "updated_at": now,
            }

        if (
            "language, confidence, created_at, updated_at FROM capture_transcripts "
            "WHERE id = %s AND user_id = %s" in qn
        ):
            tr_id, uid = str(p[0]), str(p[1])
            t = self.transcripts.get(tr_id)
            if t is None or str(t["user_id"]) != uid:
                return None
            return {
                "id": t["id"],
                "attachment_id": t["attachment_id"],
                "transcript_status": t["transcript_status"],
                "transcript_text": t.get("transcript_text"),
                "transcript_provenance": t["transcript_provenance"],
                "language": t.get("language"),
                "confidence": t.get("confidence"),
                "created_at": t["created_at"],
                "updated_at": t["updated_at"],
            }

        ql = q.lower()
        if "select value from app_settings where key" in ql:
            v = self.app_settings.get(str(p[0]))
            return {"value": v} if v is not None else None

        if "select count(*) as n from users" in ql:
            return {"n": 0}

        if "select 1 from notification_preferences" in ql:
            return None

        raise NotImplementedError(
            f"CapturesMemoryMetadataStore.fetch_one not implemented: {q[:120]}"
        )

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        q = " ".join(query.split())
        p = params or ()
        qn = re.sub(r"%s::uuid", "%s", q, flags=re.IGNORECASE)
        self.statements.append(q)

        if "FROM member_erasures" in q:
            return []  # no member was deleted

        if "FROM capture_links" in q and "WHERE capture_id = %s" in qn:
            return [dict(r) for r in self._links_of(str(p[0]), str(p[1]))]

        if q.startswith("SELECT e.entity_id FROM entities e"):
            return self._orphans(q, p)

        if q.startswith("SELECT source_id FROM entity_relations WHERE evidence_type = %s"):
            keep = set(p[3])
            return [
                {"source_id": r["source_id"]}
                for r in self._relations_of(evidence_type=p[0], evidence_id=p[1], user_id=p[2])
                if r["source_id"] not in keep
            ]

        if q.startswith("SELECT entity_id::text AS entity_id FROM entities WHERE published_from"):
            return []

        if q.startswith("SELECT id, user_id FROM captures WHERE recall_state = 'catching_up'"):
            assert "recall_next_at <= now()" in q and "ORDER BY recall_next_at NULLS FIRST" in q
            owner = str(p[0]) if "AND user_id = %s" in q else None
            due = [
                r
                for r in self.captures.values()
                if r["recall_state"] == "catching_up"
                and (r["recall_next_at"] is None or r["recall_next_at"] <= _now())
                and (owner is None or r["user_id"] == owner)
            ]
            epoch = datetime.min.replace(tzinfo=timezone.utc)
            due.sort(key=lambda r: r["recall_next_at"] or epoch)
            return [{"id": r["id"], "user_id": r["user_id"]} for r in due[: int(p[-1])]]

        if q.startswith("UPDATE captures SET") and q.endswith("older_note_offer RETURNING id"):
            changed = []
            for r in self.captures.values():
                if r["user_id"] != str(p[0]) or not r["older_note_offer"]:
                    continue
                r["older_note_offer"] = False
                if "in_chat = TRUE" in q:
                    r.update(in_chat=True, recall_state="catching_up", recall_next_at=_now())
                changed.append({"id": r["id"]})
            return changed

        if (
            "SELECT storage_key FROM capture_attachments WHERE capture_id = %s AND user_id = %s"
            in qn
        ):
            cap_id, user_id = str(p[0]), str(p[1])
            return [
                {"storage_key": a["storage_key"]}
                for a in self.attachments.values()
                if str(a["capture_id"]) == cap_id and str(a["user_id"]) == user_id
            ]

        if (
            "FROM capture_attachments" in q
            and "capture_id = %s AND user_id = %s" in qn
            and "ORDER BY created_at" in qn
        ):
            cap_id, user_id = str(p[0]), str(p[1])
            rows = [
                dict(a)
                for a in self.attachments.values()
                if str(a["capture_id"]) == cap_id and str(a["user_id"]) == user_id
            ]
            rows.sort(key=lambda r: r["created_at"])
            if "attachment_type = 'audio'" in q:
                rows = [r for r in rows if r.get("attachment_type") == "audio"]
            return rows

        if "FROM capture_transcripts WHERE capture_id = %s AND user_id = %s" in qn:
            cap_id, user_id = str(p[0]), str(p[1])
            rows = [
                dict(t)
                for t in self.transcripts.values()
                if str(t["capture_id"]) == cap_id and str(t["user_id"]) == user_id
            ]
            rows.sort(key=lambda r: r["created_at"])
            return rows

        if "FROM captures c WHERE c.user_id = %s" in q and "attachment_count" in q:
            assert "ORDER BY (c.pinned_at IS NULL), c.updated_at DESC, c.id DESC" in q
            limit, offset = int(p[-2]), int(p[-1])
            rows = self._listed(q, p[:-2])
            rows.sort(key=lambda r: (r["updated_at"], str(r["id"])), reverse=True)
            rows.sort(key=lambda r: r["pinned_at"] is None)
            sliced = rows[offset : offset + limit]
            out = []
            for r in sliced:
                cid = str(r["id"])
                ac = sum(1 for a in self.attachments.values() if str(a["capture_id"]) == cid)
                tc = sum(1 for t in self.transcripts.values() if str(t["capture_id"]) == cid)
                d = dict(r)
                d["attachment_count"] = ac
                d["transcript_count"] = tc
                out.append(d)
            return out

        if qn.startswith("SELECT scope FROM notes WHERE published_from = %s AND user_id = %s"):
            src, user_id = str(p[0]), str(p[1])
            return [
                {"scope": n["scope"]}
                for n in self.notes.values()
                if str(n.get("published_from")) == src
                and n["user_id"] == user_id
                and n["scope"] in ("shared", "system")
            ]

        if "select distinct user_id from webpush_subscriptions" in q.lower():
            return []

        raise NotImplementedError(
            f"CapturesMemoryMetadataStore.fetch_all not implemented: {q[:120]}"
        )

    def close(self) -> None:
        pass

    @contextmanager
    def transaction(self):
        """Roll ``captures`` / ``notes`` / entries back on error, as Postgres would."""
        tables = (self.captures, self.notes, self.entities, self.jobs)
        snapshot = copy.deepcopy(tables)
        relations = copy.deepcopy(self.relations)
        tombstones = list(self.tombstones)
        self.tx_depth += 1
        try:
            yield
        except Exception:
            for live, saved in zip(tables, snapshot):
                live.clear()
                live.update(saved)
            self.relations[:] = relations
            self.tombstones[:] = tombstones
            raise
        finally:
            self.tx_depth -= 1
