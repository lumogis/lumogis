# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for ``entity_edit.split_entry`` with a recording fake store (LUM-968).

Real SQL, ownership and isolation are in ``tests/integration/test_entity_split_live.py``;
this file pins statement order, what is refused before any write, and that the
post-commit work never raises.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from unittest.mock import patch

import psycopg2
import pytest
from auth import UserContext
from events import Event

from services import entity_edit

USER = UserContext(user_id="alice", is_authenticated=True)
A = str(uuid.uuid4())
EVIDENCE = [
    {"evidence_type": "DOCUMENT", "evidence_id": "/d/1.md"},
    {"evidence_type": "MEMORY", "evidence_id": "mem-1"},
]


def _locked(**kw):
    base = {
        "entity_id": A,
        "name": "Peter",
        "entity_type": "PERSON",
        "aliases": ["Pete"],
        "context_tags": ["x", "y"],
        "mention_count": 5,
        "extraction_quality": 0.9,
        "version": 3,
        "user_id": "alice",
        "scope": "personal",
        "published_from": None,
        "is_staged": False,
        "summary": "",
    }
    base.update(kw)
    return base


class Store:
    def __init__(self, locked=None, collision=None, left=2, store_error=None):
        self.locked = locked or _locked()
        self.collision = collision
        self.left = left
        self.store_error = store_error
        self.log: list[tuple[str, str, tuple]] = []

    @contextmanager
    def transaction(self):
        self.log.append(("tx", "begin", ()))
        yield
        self.log.append(("tx", "commit", ()))

    def _rec(self, kind, sql, params):
        self.log.append((kind, " ".join(sql.split()), tuple(params or ())))

    def execute(self, sql, params=None):
        self._rec("exec", sql, params)

    def fetch_all(self, sql, params=None):
        self._rec("all", sql, params)
        if "SELECT DISTINCT evidence_type, evidence_id" in sql:
            return list(EVIDENCE)
        return []

    def fetch_one(self, sql, params=None):
        self._rec("one", sql, params)
        if "pg_advisory_xact_lock" in sql:
            return {}
        if "FOR UPDATE" in sql:
            return self.locked
        if "SELECT entity_id, name, aliases, is_staged FROM entities" in sql:
            return self.collision
        if sql.startswith("INSERT INTO entities"):
            return {"entity_id": params[0]}
        if "SELECT count(*) AS n FROM entity_relations" in sql:
            return {"n": self.left}
        if sql.startswith("SELECT * FROM entities"):
            return {**_locked(), "entity_id": params[0], "name": "row-" + params[0][:4]}
        return None

    def index(self, fragment: str) -> int:
        return next(i for i, (_, s, _) in enumerate(self.log) if fragment in s)

    def has(self, fragment: str) -> bool:
        return any(fragment in s for _, s, _ in self.log)


@pytest.fixture
def env(monkeypatch):
    calls: dict = {"refresh": [], "retract": [], "constraints": [], "share": []}
    store_holder: dict = {}

    def engine(ms, *, from_id, to_id, relation_ids, user_id):
        ms.log.append(("engine", "move_mentions", (from_id, to_id, tuple(relation_ids))))
        return len(set(relation_ids))

    monkeypatch.setattr(entity_edit.entity_merge, "move_mentions_in_transaction", engine)
    monkeypatch.setattr(
        entity_edit, "_resolve_own", lambda user, eid, which: _locked(entity_id=eid)
    )
    monkeypatch.setattr(
        entity_edit,
        "_refresh_search_point",
        lambda row: calls["refresh"].append(row["entity_id"]) or True,
    )
    monkeypatch.setattr(entity_edit, "_refresh_shared_projections", lambda row, user: True)
    monkeypatch.setattr(
        entity_edit.entity_constraints,
        "run_batch_constraints",
        lambda ids, uid: calls["constraints"].append((tuple(ids), uid)),
    )
    from services import document_entity_cascade as cascade

    monkeypatch.setattr(
        cascade,
        "share_entry_via_documents",
        lambda row, *, actor, file_paths: calls["share"].append(tuple(file_paths)) or (False, []),
    )
    monkeypatch.setattr(
        cascade,
        "retract_split_original",
        lambda **kw: calls["retract"].append(kw) or 0,
    )
    lifted: list = []
    monkeypatch.setattr(
        entity_edit.entity_name_rules, "lift_blocks", lambda ms, **kw: lifted.append(kw)
    )
    calls["lifted"] = lifted

    def use(store: Store):
        store_holder["ms"] = store
        monkeypatch.setattr(entity_edit.config, "get_metadata_store", lambda: store)
        return store

    calls["use"] = use
    return calls


def _split(**over):
    kw = {
        "version": 3,
        "name": "Peter K",
        "relation_ids": [11, 12],
        "other_names": [],
        "remove_from_original": [],
    }
    kw.update(over)
    return entity_edit.split_entry(USER, A, **kw)


def test_SP1_ordering_facts(env):
    st = env["use"](Store())
    _split()
    assert st.index("pg_advisory_xact_lock") < st.index("FOR UPDATE")
    assert st.index("SELECT entity_id, name, aliases, is_staged") < st.index("INSERT INTO entities")
    assert st.index("INSERT INTO entities") < st.index("move_mentions")
    assert st.index("move_mentions") < st.index("SELECT count(*) AS n FROM entity_relations")
    assert st.index("move_mentions") < st.index("INSERT INTO known_distinct_entity_pairs")
    assert st.index("INSERT INTO known_distinct_entity_pairs") < st.index("commit")


def test_SP2_version_conflict_writes_nothing(env):
    st = env["use"](Store(locked=_locked(version=9)))
    with pytest.raises(entity_edit.EntityVersionConflict) as e:
        _split()
    assert e.value.current_version == 9
    assert not st.has("INSERT INTO entities")


def test_SP3_same_name_as_original_is_name_in_use_naming_the_original(env):
    st = env["use"](Store())
    with pytest.raises(entity_edit.EntityNameInUse) as e:
        _split(name="PETER")
    assert e.value.conflicting_entity_id == A and e.value.conflicting_name == "Peter"
    assert not st.has("INSERT INTO entities")


def test_SP4_only_new_forms_are_collision_checked_and_original_pk_is_excluded(env):
    st = env["use"](Store())
    _split(other_names=["Petey"])
    kind, sql, params = next(
        x for x in st.log if "SELECT entity_id, name, aliases, is_staged" in x[1]
    )
    assert params[:2] == ("alice", A)
    assert params[2] == params[3] == ["Peter K", "Petey"]  # inherited forms absent


def test_SP5_remove_from_original_must_be_an_other_name(env):
    st = env["use"](Store())
    with pytest.raises(entity_edit.EntityNotAnOtherName) as e:
        _split(remove_from_original=["Peter"])
    assert e.value.name == "Peter"
    assert not st.has("INSERT INTO entities")


def test_SP6_removed_names_are_kept_on_the_new_entry(env):
    st = env["use"](Store())
    _split(remove_from_original=["pete"])
    insert = next(x for x in st.log if x[1].startswith("INSERT INTO entities"))
    assert "Pete" in insert[2][3] and "Peter" in insert[2][3]
    upd = next(x for x in st.log if x[1].startswith("UPDATE entities SET aliases"))
    assert upd[2][0] == []  # the original's other names minus the removed one


def test_SP7_takes_all_raises_after_the_move_so_the_transaction_rolls_back(env):
    st = env["use"](Store(left=0))
    with pytest.raises(entity_edit.EntitySplitTakesAll):
        _split()
    assert st.has("move_mentions") and not st.has("commit")
    assert not st.has("INSERT INTO known_distinct_entity_pairs")


def test_SP8_store_error_is_unavailable(env):
    st = env["use"](Store())
    with patch.object(
        entity_edit.entity_merge,
        "move_mentions_in_transaction",
        side_effect=psycopg2.OperationalError("down"),
    ):
        with pytest.raises(entity_edit.EntityStoreUnavailable):
            _split()
    assert not st.has("commit")


def test_SP9_post_commit_failures_never_raise(env, monkeypatch):
    env["use"](Store())
    from services import document_entity_cascade as cascade

    monkeypatch.setattr(
        entity_edit, "_refresh_search_point", lambda row: (_ for _ in ()).throw(RuntimeError("x"))
    )
    monkeypatch.setattr(
        cascade,
        "share_entry_via_documents",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")),
    )
    out = _split()
    assert out.moved == 2 and out.shared_copy is False and out.search_ready is False


def test_SP10_lift_blocks_keys_are_new_name_and_new_forms_at_the_original_kind(env):
    env["use"](Store())
    _split(other_names=["Petey"])
    (kw,) = env["lifted"]
    from services import entity_name_rules as r

    assert kw["keys"] == [r.name_key("Peter K"), r.name_key("Peter K"), r.name_key("Petey")]
    assert kw["entity_type"] == r.kind_key("PERSON")


def test_SP11_every_original_name_is_inherited_server_side(env):
    st = env["use"](Store())
    _split()
    insert = next(x for x in st.log if x[1].startswith("INSERT INTO entities"))
    assert insert[2][1] == "Peter K" and insert[2][3] == ["Peter", "Pete"]
    st2 = env["use"](Store())
    _split(other_names=["Petey"])
    insert2 = next(x for x in st2.log if x[1].startswith("INSERT INTO entities"))
    assert insert2[2][3] == ["Peter", "Pete", "Petey"]
    st3 = env["use"](Store())
    _split(name="Pete")  # a form equal to the new name drops out of the other names
    insert3 = next(x for x in st3.log if x[1].startswith("INSERT INTO entities"))
    assert insert3[2][1] == "Pete" and insert3[2][3] == ["Peter"]


def test_SP12_edge_statements_skip_self_loops_and_guard_on_bank(env):
    st = env["use"](Store())
    _split()
    edges = [s for k, s, _ in st.log if s.startswith("UPDATE entity_edges")]
    assert len(edges) == 2
    for sql in edges:
        assert "src_entity_id <> e.dst_entity_id" in sql and "w.bank = e.bank" in sql
        assert "graph_projected_at = NULL" in sql and "reconcile_attempts = 0" in sql
    params = [p for k, s, p in st.log if s.startswith("UPDATE entity_edges")]
    assert params[0][3] == ["/d/1.md", "mem-1"]  # moved evidence ids, every type


def test_SP13_original_over_50_names_splits_and_one_extra_name_is_too_many_aliases(
    env,
):
    forms = [f"alias {i}" for i in range(60)]
    st = env["use"](Store(locked=_locked(aliases=forms)))
    _split()
    insert = next(x for x in st.log if x[1].startswith("INSERT INTO entities"))
    assert len(insert[2][3]) == 61  # the original's name + 60 other names
    st2 = env["use"](Store(locked=_locked(aliases=forms)))
    with pytest.raises(entity_edit.EntityNameInvalid) as e:
        _split(other_names=["one more"])
    assert e.value.reason == "too_many_aliases" and not st2.has("INSERT INTO entities")


def test_SP14_search_ready_and_constraints(env, monkeypatch):
    env["use"](Store())
    new_ids: list = []

    def refresh(row):
        new_ids.append(row["entity_id"])
        return len(new_ids) != 1  # the first call is the new entry's

    monkeypatch.setattr(entity_edit, "_refresh_search_point", refresh)
    out = _split()
    assert out.search_ready is False
    ((ids, uid),) = env["constraints"]
    assert uid == "alice" and ids[0] == A and len(ids) == 2

    env["use"](Store())
    monkeypatch.setattr(
        entity_edit.entity_constraints,
        "run_batch_constraints",
        lambda *a: (_ for _ in ()).throw(RuntimeError("x")),
    )
    assert _split().moved == 2


def test_SP15_split_fires_no_entity_created(env, monkeypatch):
    env["use"](Store())
    fired: list = []
    import hooks

    monkeypatch.setattr(hooks, "fire", lambda ev, *a, **k: fired.append(ev))
    monkeypatch.setattr(hooks, "fire_background", lambda ev, *a, **k: fired.append(ev))
    _split()
    assert Event.ENTITY_CREATED not in fired


def test_SP16_failed_household_copy_skips_the_original_retraction(env, monkeypatch):
    from services import document_entity_cascade as cascade

    env["use"](Store())
    monkeypatch.setattr(cascade, "share_entry_via_documents", lambda *a, **k: (False, ["/d/1.md"]))
    out = _split()
    assert out.shared_copy is False and env["retract"] == []
    monkeypatch.setattr(cascade, "share_entry_via_documents", lambda *a, **k: (True, ["/d/1.md"]))
    out = _split()
    assert out.shared_copy is True
    (kw,) = env["retract"]
    assert kw["shared_paths"] == ["/d/1.md"] and kw["original_id"] == A


def test_SP17_new_row_takes_column_defaults(env):
    st = env["use"](Store())
    _split()
    insert = next(s for k, s, p in st.log if s.startswith("INSERT INTO entities"))
    for col in ("summary", "staged_summary", "memory_type", "last_verified_at"):
        assert col not in insert
