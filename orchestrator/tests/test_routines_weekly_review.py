# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Weekly review: what it reads and where it writes (LUM-959).

Wiring, JSON shape, per-member output folders and the path guard. Whether the
sessions it reads are the right ones for each member is proved against real
stores in ``tests/integration/test_memory_scope_isolation_live.py``.
"""

import json
from datetime import datetime
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from models.memory import SessionSummary

import config
from services import memory
from services import privacy_mode
from services import routines


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Fake stores, no LLM, outbox under tmp_path. Records every outside call."""
    calls = SimpleNamespace(vs=[], fetch_all=[], model=[], sessions=[])
    monkeypatch.setattr(routines, "_OUTBOX", tmp_path / "outbox")

    def fetch_all(*a, **k):
        calls.fetch_all.append(a)
        return []

    store = SimpleNamespace(fetch_all=fetch_all, fetch_one=lambda *a, **k: None)
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    monkeypatch.setattr(
        config, "get_vector_store", lambda *a, **k: calls.vs.append(1) or SimpleNamespace()
    )

    def resolve_job_model(*a, **k):
        calls.model.append(a)
        return None

    monkeypatch.setattr(privacy_mode, "resolve_job_model", resolve_job_model)

    rows = []

    def fake_recent(limit=10, user_id="default", *, scope_filter=None):
        calls.sessions.append({"limit": limit, "user_id": user_id})
        return list(rows) or [
            SessionSummary(
                session_id="11111111-1111-1111-1111-111111111111",
                summary=f"summary-of-{user_id}",
                topics=["t"],
                scope="personal",
            )
        ]

    monkeypatch.setattr(memory, "recent_sessions", fake_recent)
    calls.rows = rows
    return calls


def test_weekly_review_reads_visible_recent_sessions_only(env, tmp_path):
    utc = timezone.utc
    env.rows.extend(
        [
            SessionSummary(
                session_id="aaaaaaaa-0000-0000-0000-000000000001",
                summary="one",
                topics=["x"],
                scope="personal",
                updated_at=datetime(2026, 11, 22, tzinfo=utc),
            ),
            SessionSummary(
                session_id="aaaaaaaa-0000-0000-0000-000000000002",
                summary="two",
                topics=[],
                scope="shared",
                updated_at=None,
            ),
        ]
    )

    out = routines._run_weekly_review(user_id="u1")
    review = json.loads(Path(out).read_text())

    assert env.sessions == [{"limit": 5, "user_id": "u1"}]
    assert env.vs == []  # the routine never asks for the vector store
    got = review["recent_sessions"]
    assert [e["summary"] for e in got] == ["one", "two"]
    for e in got:
        assert set(e) == {"session_id", "summary", "topics", "scope", "updated_at"}
    assert got[0]["updated_at"] == "2026-11-22T00:00:00+00:00"
    assert got[1]["updated_at"] is None
    assert got[0]["scope"] == "personal" and got[1]["scope"] == "shared"


def test_weekly_review_writes_one_file_per_member(env, tmp_path):
    paths = {uid: routines._run_weekly_review(user_id=uid) for uid in ("alice", "bob", "default")}

    for uid, p in paths.items():
        assert p == str((tmp_path / "outbox" / uid).resolve() / f"weekly_review_{_today()}.json")
        assert Path(p).exists()
    alice_text = Path(paths["alice"]).read_text()
    assert "summary-of-alice" in alice_text
    assert "summary-of-bob" not in alice_text
    assert list((tmp_path / "outbox").glob("weekly_review_*.json")) == []


@pytest.mark.parametrize("uid", ["", "   ", ".", "..", "../x", "a/b", "/etc", "a\\b"])
def test_user_outbox_rejects_unsafe_ids(env, tmp_path, uid):
    with pytest.raises(ValueError):
        routines._user_outbox(uid)
    assert {p.name for p in tmp_path.iterdir()} <= {"outbox"}
    outbox = tmp_path / "outbox"
    assert not outbox.exists() or list(outbox.iterdir()) == []


def test_user_outbox_refuses_a_symlink_out_of_the_outbox(env, tmp_path):
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (outbox / "evil").symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(ValueError):
        routines._user_outbox("evil")

    good = routines._user_outbox("good")
    assert good == (outbox / "good").resolve()
    assert good.is_dir()
    assert list(elsewhere.iterdir()) == []


def test_unsafe_user_id_fails_before_any_read_or_model_call(env, monkeypatch):
    with pytest.raises(ValueError):
        routines._run_weekly_review(user_id="../x")
    assert env.fetch_all == [] and env.sessions == [] and env.model == []

    recorded = []
    monkeypatch.setattr(
        routines,
        "_load_routine_row",
        lambda name, uid: {
            "name": "weekly_review",
            "user_id": "../x",
            "requires_approval": True,
            "approved_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
            "steps": [],
        },
    )
    monkeypatch.setattr(routines, "_update_last_run", lambda *a, **k: recorded.append("run"))
    monkeypatch.setattr(routines, "_write_routine_audit", lambda *a, **k: recorded.append("audit"))

    result = routines.run_routine("weekly_review", user_id="../x")

    assert result["success"] is False
    assert "user_id" in result["error"]
    assert recorded == []  # a failed run is not recorded as run
    assert env.fetch_all == [] and env.sessions == [] and env.model == []


def test_inbox_digest_stays_flat(env, monkeypatch, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "note.txt").write_text("hi")
    monkeypatch.setattr(config, "get_inbox_path", lambda: inbox)

    out = routines._run_inbox_digest(user_id="alice")

    assert out == str(tmp_path / "outbox" / f"inbox_digest_{_today()}.json")
    assert Path(out).exists()


def test_user_outbox_refuses_a_symlink_to_the_outbox_itself(env, tmp_path):
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    (outbox / "me").symlink_to(outbox, target_is_directory=True)

    with pytest.raises(ValueError):
        routines._user_outbox("me")
