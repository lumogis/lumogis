# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-969 (ADR 412): a Document, Session, Note or AudioMemo node whose row is gone is removed.

Hermetic. A fake graph store interprets the three query shapes of
``graph.evidence_cleanup``; a fake metadata store answers the row reads from
``{table: {(id, user_id)}}``. The real SQL and Cypher run in Core's live test
``tests/integration/test_graph_items_removed_falkordb_live.py``.
"""

from __future__ import annotations

import logging
import re

import pytest
from graph import evidence_cleanup
from graph import reconcile
from graph import writer

import config

USER = "alice"
SID = "aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"
PATH = "/uploads/alice/Secret Plan.pdf"


class _GS:
    def __init__(self, *nodes):
        self.nodes = [dict(n) for n in nodes]
        self.deletes: list[dict] = []
        self.fail_scan_of: str | None = None

    def create_node(self, *, labels, properties):
        self.nodes.append({"label": labels[0], **properties})
        return str(len(self.nodes))

    def query(self, cypher, params=None):
        params = params or {}
        found = re.search(r"\(n:(\w+)\)", cypher)
        if not found:
            return []
        label = found.group(1)
        mine = [n for n in self.nodes if n["label"] == label]
        if "DETACH DELETE" in cypher:
            gone = [
                n
                for n in mine
                if n["user_id"] == params["uid"] and n["lumogis_id"] in params["ids"]
            ]
            self.deletes.append(dict(params))
            self.nodes = [n for n in self.nodes if n not in gone]
            return [{"deleted": len(gone)}]
        if "published_from" in cypher:
            fold = str.lower if "toLower" in cypher else str
            return [
                {"lid": n["lumogis_id"]}
                for n in mine
                if n["user_id"] == params["uid"]
                and params["id"]
                in (fold(n["lumogis_id"]), fold(str(n.get("published_from") or "")))
            ]
        if label == self.fail_scan_of:
            raise RuntimeError(f"graph down while reading {PATH}")
        rows = [
            {"uid": n["user_id"], "lid": n["lumogis_id"], "page_id": i} for i, n in enumerate(mine)
        ]
        return rows[params["after"] + 1 :][: params["n"]]

    def left(self) -> set[tuple[str, str, str]]:
        return {(n["label"], n["user_id"], n["lumogis_id"]) for n in self.nodes}


class _MS:
    def __init__(self, rows=None, *, accounts=True, fail: str | None = None):
        self.rows = rows or {}
        self.accounts = accounts
        self.fail = fail

    def fetch_one(self, sql, params=None):
        assert "FROM users" in sql
        return {"any_row": self.accounts}

    def fetch_all(self, sql, params=None):
        if self.fail and self.fail in sql:
            raise RuntimeError(f"postgres down while reading {PATH}")
        ids = set(params[0])
        tables = re.findall(r"FROM (\w+)", sql)
        assert tables
        return [
            {"id": i, "user_id": u} for t in tables for i, u in self.rows.get(t, ()) if i in ids
        ]

    def execute(self, sql, params=None):
        pass


def _node(label, lid, user=USER, **props):
    return {"label": label, "lumogis_id": lid, "user_id": user, **props}


@pytest.fixture(autouse=True)
def _forget_sightings():
    evidence_cleanup._seen_gone.clear()
    yield
    evidence_cleanup._seen_gone.clear()


def _use(monkeypatch, gs, ms):
    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: gs)
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)


def _remove(gs, ms, kind, eid, user=USER):
    return evidence_cleanup.remove_if_gone(
        gs, ms, evidence_type=kind, evidence_id=eid, user_id=user
    )


# ── remove_if_gone ───────────────────────────────────────────────────────────


def test_removes_own_node_and_copies_without_a_row():
    gs = _GS(
        _node("Note", "n1"),
        _node("Note", "copy-1", published_from="n1"),
        _node("Note", "other"),
    )
    assert _remove(gs, _MS(), "NOTE", "n1") == 2
    assert gs.left() == {("Note", USER, "other")}


@pytest.mark.parametrize("table", ["notes", "captures"])
def test_keeps_nodes_that_have_a_row(table):
    """A Learn keys its Note node by the capture id, so ``captures`` counts too."""
    gs = _GS(_node("Note", "n1"), _node("Note", "copy-1", published_from="n1"))
    ms = _MS({table: {("n1", USER)}})
    assert _remove(gs, ms, "NOTE", "n1") == 1  # only the copy has no row
    assert gs.left() == {("Note", USER, "n1")}


def test_keeps_a_copy_that_has_a_row():
    gs = _GS(_node("Session", "copy-1", published_from=SID))
    ms = _MS({"sessions": {("copy-1", USER)}})
    assert _remove(gs, ms, "SESSION", SID) == 0
    assert gs.left() == {("Session", USER, "copy-1")}


def test_never_touches_another_members_node():
    gs = _GS(_node("Document", PATH), _node("Document", PATH, user="bob"))
    assert _remove(gs, _MS(), "DOCUMENT", PATH) == 1
    assert gs.left() == {("Document", "bob", PATH)}


def test_row_of_another_member_does_not_keep_the_node():
    gs = _GS(_node("Document", PATH))
    ms = _MS({"file_index": {(PATH, "bob")}})
    assert _remove(gs, ms, "DOCUMENT", PATH) == 1


def test_uuid_ids_compare_in_lower_case():
    gs = _GS(_node("Session", SID.upper()))
    ms = _MS({"sessions": {(SID, USER)}})
    assert _remove(gs, ms, "SESSION", SID) == 0
    assert _remove(gs, _MS(), "SESSION", SID) == 1
    assert gs.left() == set()


def test_document_paths_compare_exactly():
    gs = _GS(_node("Document", PATH.lower()))
    assert _remove(gs, _MS(), "DOCUMENT", PATH) == 0
    assert gs.left() == {("Document", USER, PATH.lower())}


@pytest.mark.parametrize(
    "table", ["file_index", "external_documents", "email_attachment_ingest_log"]
)
def test_document_counts_each_record_as_existing(table):
    gs = _GS(_node("Document", PATH))
    assert _remove(gs, _MS({table: {(PATH, USER)}}), "DOCUMENT", PATH) == 0
    assert gs.left() == {("Document", USER, PATH)}


def test_deletes_nothing_when_the_row_read_fails():
    gs = _GS(_node("AudioMemo", "a1"))
    with pytest.raises(RuntimeError):
        _remove(gs, _MS(fail="audio_memos"), "AUDIO", "a1")
    assert gs.deletes == []


# ── on_evidence_removed ──────────────────────────────────────────────────────


def test_handler_goes_on_after_a_failing_ref_and_skips_unknown_types(monkeypatch, caplog):
    gs = _GS(_node("Note", "n1"), _node("Document", PATH))
    _use(monkeypatch, gs, _MS(fail="notes"))
    with caplog.at_level(logging.DEBUG):
        writer.on_evidence_removed(
            user_id=USER,
            refs=[
                {"evidence_type": "NOTE", "evidence_id": "n1"},
                {"evidence_type": "PERSON", "evidence_id": "x"},
                {"evidence_type": "DOCUMENT", "evidence_id": PATH},
            ],
        )
    assert gs.left() == {("Note", USER, "n1")}
    assert PATH not in caplog.text


def test_handler_never_raises(monkeypatch):
    def _boom():
        raise RuntimeError("no store")

    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: _GS())
    monkeypatch.setattr(config, "get_metadata_store", _boom)
    writer.on_evidence_removed(user_id=USER, refs=[{"evidence_type": "NOTE", "evidence_id": "n1"}])


def test_webhook_resolves_evidence_removed_handler():
    from models.webhook import WebhookEvent
    from routes.webhook import _resolve_handler

    assert _resolve_handler(WebhookEvent.EVIDENCE_REMOVED) is writer.on_evidence_removed


# ── on_session_ended ─────────────────────────────────────────────────────────


def _session_ended(monkeypatch, gs, ms):
    _use(monkeypatch, gs, ms)
    writer.on_session_ended(
        session_id=SID, summary="s", topics=[], entities=[], entity_ids=[], user_id=USER
    )


def test_session_ended_for_a_deleted_chat_leaves_no_node(monkeypatch):
    gs = _GS()
    _session_ended(monkeypatch, gs, _MS())
    assert gs.left() == set()


def test_session_ended_keeps_the_node_of_a_saved_chat(monkeypatch):
    gs = _GS()
    _session_ended(monkeypatch, gs, _MS({"sessions": {(SID, USER)}}))
    assert gs.left() == {("Session", USER, SID)}


# ── sweep_gone_items ─────────────────────────────────────────────────────────


def _leftovers():
    return _GS(
        _node("Document", PATH),
        _node("Session", SID),
        _node("Note", "n1"),
        _node("AudioMemo", "a1"),
        _node("Person", "p1"),
    )


def test_sweep_deletes_only_on_the_second_sighting(monkeypatch, caplog):
    gs = _leftovers()
    _use(monkeypatch, gs, _MS())
    with caplog.at_level(logging.DEBUG):
        assert evidence_cleanup.sweep_gone_items() == 0
        assert gs.deletes == []
        assert evidence_cleanup.sweep_gone_items() == 4
    assert gs.left() == {("Person", USER, "p1")}
    (warning,) = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "Document=1" in warning.getMessage()
    assert PATH not in caplog.text and SID not in caplog.text


def test_sweep_forgets_an_item_whose_row_appears(monkeypatch):
    gs, ms = _GS(_node("Session", SID)), _MS()
    _use(monkeypatch, gs, ms)
    evidence_cleanup.sweep_gone_items()
    ms.rows = {"sessions": {(SID, USER)}}
    assert evidence_cleanup.sweep_gone_items() == 0
    ms.rows = {}
    assert evidence_cleanup.sweep_gone_items() == 0  # a first sighting again
    assert gs.left() == {("Session", USER, SID)}


def test_sweep_deletes_nothing_without_accounts(monkeypatch, caplog):
    gs = _leftovers()
    _use(monkeypatch, gs, _MS(accounts=False))
    evidence_cleanup.sweep_gone_items()
    evidence_cleanup.sweep_gone_items()
    assert gs.deletes == []
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_sweep_skips_nodes_without_both_ids(monkeypatch):
    gs = _GS(_node("Note", None), _node("Note", "n1", user=None))
    _use(monkeypatch, gs, _MS())
    evidence_cleanup.sweep_gone_items()
    assert evidence_cleanup.sweep_gone_items() == 0
    assert gs.deletes == []


def test_sweep_failure_in_one_kind_keeps_its_sightings_and_does_not_stop_the_others(
    monkeypatch, caplog
):
    gs, ms = _leftovers(), _MS()
    _use(monkeypatch, gs, ms)
    evidence_cleanup.sweep_gone_items()
    gs.fail_scan_of = "Session"
    with caplog.at_level(logging.DEBUG):
        assert evidence_cleanup.sweep_gone_items() == 3
    assert PATH not in caplog.text
    gs.fail_scan_of = None
    assert evidence_cleanup.sweep_gone_items() == 1  # the earlier sighting still counts


def test_sweep_deletes_in_batches(monkeypatch):
    gs = _GS(*[_node("Note", f"n{i}") for i in range(450)])
    _use(monkeypatch, gs, _MS())
    evidence_cleanup.sweep_gone_items()
    assert evidence_cleanup.sweep_gone_items() == 450
    assert [len(d["ids"]) for d in gs.deletes] == [200, 200, 50]


# ── the hourly job ───────────────────────────────────────────────────────────


def _job(monkeypatch, *, adopted=True, shared_pass=lambda **k: {}):
    swept: list[bool] = []
    monkeypatch.setattr("graph.legacy_owner.adopt_default_nodes", lambda: adopted)
    monkeypatch.setattr(reconcile, "garbage_collect_orphan_nodes", shared_pass)
    monkeypatch.setattr(evidence_cleanup, "sweep_gone_items", lambda: swept.append(True))
    reconcile.run_shared_orphan_sweep()
    return swept


def test_hourly_job_sweeps_items(monkeypatch):
    assert _job(monkeypatch) == [True]


def test_hourly_job_does_not_sweep_when_adoption_failed(monkeypatch):
    assert _job(monkeypatch, adopted=False) == []


def test_hourly_job_sweeps_when_the_shared_pass_raises(monkeypatch):
    def _boom(**_k):
        raise RuntimeError("shared pass")

    assert _job(monkeypatch, shared_pass=_boom) == [True]
