# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Ingest-orchestration tests for code-structure ingest (LUM-301).

Most use an in-memory ``FakeGraphStore`` with MERGE semantics to exercise the
walk→parse→map→project→sweep pipeline without FalkorDB. The idempotency proof
that must catch a CREATE-vs-MERGE regression is a separate DB-backed test,
skipped automatically when FalkorDB is unavailable (runs in CI).
"""

import re
import threading
import uuid

import pytest
from codegraph.ingest import ingest_roots
from codegraph.models import CodegraphLimitExceeded


class FakeGraphStore:
    """Minimal MERGE-semantics double for the code-structure projector.

    Nodes MERGE on (lumogis_id, user_id); edges MERGE on (from,to,rel,evidence_id);
    sweeps delete rows from older runs (per file, or the whole run's: the fake
    mirrors the three ``sweep_code_structure_run`` queries; the DB-backed test below
    proves the real Cypher).
    """

    def __init__(self, fail_on_edge: str | None = None):
        self.nodes: dict[tuple[str, str], dict] = {}
        self.labels: dict[tuple[str, str], str] = {}
        self.edges: dict[tuple[str, str, str, str], str] = {}  # -> ingest_run_id
        self._fail_on_edge = fail_on_edge

    def create_node(self, labels, properties):
        key = (properties["lumogis_id"], properties["user_id"])
        self.nodes[key] = dict(properties)
        self.labels[key] = labels[0]
        return f"n:{properties['lumogis_id']}"

    def _drop(self, doomed):
        for k in doomed:
            self.nodes.pop(k, None)
        ids = {k[0] for k in doomed}
        self.edges = {e: v for e, v in self.edges.items() if not ids & {e[0], e[1]}}

    def _full_sweep(self, cypher, params):
        run, uid, keep = params["run"], params["uid"], params.get("keep", [])
        if "DELETE r" in cypher:
            self.edges = {
                e: v
                for e, v in self.edges.items()
                if v == run or self.nodes[(e[0], uid)].get("file") in keep
            }
            return []
        label = "Library" if "(n:Library)" in cypher else "Component"
        linked = {e[1] for e in self.edges}
        self._drop(
            [
                k
                for k, p in self.nodes.items()
                if self.labels[k] == label
                and p["user_id"] == uid
                and p["bank"] == params["bank"]
                and p["ingest_run_id"] != run
                and (k[0] not in linked if label == "Library" else p["file"] not in keep)
            ]
        )
        return []

    def query(self, cypher, params=None):
        params = params or {}
        if "DELETE" in cypher and "bank" in params:
            return self._full_sweep(cypher, params)
        if "DETACH DELETE" in cypher:
            doomed = [
                k
                for k, p in self.nodes.items()
                if p.get("user_id") == params.get("uid")
                and p.get("evidence_type") == params.get("etype")
                and p.get("file") == params.get("file")
                and p.get("ingest_run_id") != params.get("run")
            ]
            self._drop(doomed)
            return []
        if "MERGE (a)" in cypher:
            rel = re.search(r"-\[r:(\w+)", cypher).group(1)
            if self._fail_on_edge and rel == self._fail_on_edge:
                raise RuntimeError("simulated FalkorDB failure")
            a = (params["from_id"], params["uid"])
            b = (params["to_id"], params["uid"])
            if a in self.nodes and b in self.nodes:
                self.edges[(params["from_id"], params["to_id"], rel, params["eid"])] = params["run"]
                return [{"ok": 1}]
            return []
        return []


_REPO_A_PY = b"import requests\n\n\ndef a():\n    return b()\n\n\ndef b():\n    return 1\n"


def _write_repo(tmp_path):
    (tmp_path / "a.py").write_bytes(_REPO_A_PY)
    return str(tmp_path)


def test_ingest_roots_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_LANGS", "python,typescript")
    gs = FakeGraphStore()
    root = _write_repo(tmp_path)
    report = ingest_roots([root], "coding", gs=gs)
    assert report.files_parsed == 1
    assert report.components > 0
    assert report.edges > 0  # at least the a->b CALLS edge
    # a CALLS edge and a DEPENDS_ON-to-Library edge were projected
    rels = {e[2] for e in gs.edges}
    assert "CALLS" in rels
    assert "DEPENDS_ON" in rels


def test_ingest_skips_oversize(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_MAX_FILE_KB", "1")
    big = tmp_path / "big.py"
    big.write_bytes(b"x = 1\n" + b"# pad\n" * 5000)  # > 1 KB
    gs = FakeGraphStore()
    report = ingest_roots([str(tmp_path)], "coding", gs=gs)
    assert any(p.endswith("big.py") for p in report.oversize_skipped)
    assert report.files_parsed == 0


def test_ingest_counts_unresolved_calls(tmp_path):
    (tmp_path / "u.py").write_bytes(b"def a():\n    return missing()\n")
    gs = FakeGraphStore()
    report = ingest_roots([str(tmp_path)], "coding", gs=gs)
    assert report.unresolved_calls == 1


def test_partial_failure_leaves_prior_intact(tmp_path):
    # First successful run populates the store.
    (tmp_path / "a.py").write_bytes(b"def a():\n    return b()\n\n\ndef b():\n    return 1\n")
    gs = FakeGraphStore()
    first = ingest_roots([str(tmp_path)], "coding", gs=gs)
    nodes_before = dict(gs.nodes)
    assert first.components > 0

    # Second run fails while writing CALLS edges (after nodes were MERGEd).
    gs._fail_on_edge = "CALLS"
    with pytest.raises(RuntimeError):
        ingest_roots([str(tmp_path)], "coding", gs=gs)
    # Nodes from the prior complete generation are still present (no half-delete:
    # the sweep never ran because projection raised first).
    assert nodes_before.keys() <= gs.nodes.keys()


def test_report_counts_match_actual_nodes_edges(tmp_path):
    # P2-1/P2-2: report.components/edges must equal the real (deduped) counts.
    # x.py has a duplicate call site (a->b twice) and both files import requests.
    (tmp_path / "x.py").write_bytes(
        b"import requests\n\n\ndef a():\n    b()\n    return b()\n\n\ndef b():\n    return 1\n"
    )
    (tmp_path / "y.py").write_bytes(b"import requests\n")
    gs = FakeGraphStore()
    report = ingest_roots([str(tmp_path)], "coding", gs=gs)
    # One distinct CALLS edge despite two call sites; one Library despite two files.
    assert report.components == len(gs.nodes)
    assert report.edges == len(gs.edges)
    assert len([e for e in gs.edges if e[2] == "CALLS"]) == 1


def test_concurrent_ingest_is_serialized(tmp_path, monkeypatch):
    """Second reindex waits for the first project+sweep to finish (no cross-run sweep)."""
    from codegraph import ingest as ingest_mod
    from graph import writer as writer_mod

    held = threading.Event()
    proceed = threading.Event()
    orig_project = writer_mod.project_code_structure

    def holding_project(*args, **kwargs):
        held.set()
        proceed.wait(timeout=5)
        return orig_project(*args, **kwargs)

    monkeypatch.setattr(writer_mod, "project_code_structure", holding_project)

    gs = FakeGraphStore()
    (tmp_path / "a.py").write_bytes(b"def a():\n    return 1\n")
    root = str(tmp_path)

    t1 = threading.Thread(target=lambda: ingest_roots([root], "coding", gs=gs))
    t1.start()
    held.wait(timeout=5)
    assert not ingest_mod._INGEST_LOCK.acquire(blocking=False)
    proceed.set()
    t1.join(timeout=10)

    ingest_roots([root], "coding", gs=gs)
    run_ids = {p.get("ingest_run_id") for p in gs.nodes.values()}
    assert len(run_ids) == 1
    assert gs.nodes


def _files(gs) -> set[str]:
    return {p["file"] for p in gs.nodes.values() if p.get("file")}


def _libraries(gs) -> set[str]:
    return {p["name"] for p in gs.nodes.values() if p.get("kind") == "library"}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A configured root with one file that stays (LUM-536 full-sweep tests)."""
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_ROOTS", str(root))
    (root / "keep.py").write_bytes(b"import requests\n\n\ndef k():\n    return 1\n")
    return root


def test_deleted_file_nodes_swept(repo):
    (repo / "gone.py").write_bytes(b"import numpy\nimport requests\n\n\ndef a():\n    return 1\n")
    gs = FakeGraphStore()
    ingest_roots(gs=gs)
    assert _files(gs) == {"keep.py", "gone.py"}
    (repo / "gone.py").unlink()
    report = ingest_roots(gs=gs)
    assert report.full_sweep is True
    assert _files(gs) == {"keep.py"}
    assert _libraries(gs) == {"requests"}  # numpy has no importer left
    assert report.components == len(gs.nodes)
    assert report.edges == len(gs.edges)


def test_renamed_file_nodes_replaced(repo):
    old = repo / "old_name.py"
    old.write_bytes(b"def a():\n    return b()\n\n\ndef b():\n    return 1\n")
    gs = FakeGraphStore()
    first = ingest_roots(gs=gs)
    old.rename(repo / "new_name.py")
    second = ingest_roots(gs=gs)
    assert _files(gs) == {"keep.py", "new_name.py"}
    assert {p["ingest_run_id"] for p in gs.nodes.values()} == {second.ingest_run_id}
    assert (first.components, first.edges) == (second.components, second.edges)


def test_full_sweep_drops_edges_of_removed_calls(repo):
    (repo / "c.py").write_bytes(b"def a():\n    return b()\n\n\ndef b():\n    return 1\n")
    gs = FakeGraphStore()
    ingest_roots(gs=gs)
    assert [e for e in gs.edges if e[2] == "CALLS"]
    (repo / "c.py").write_bytes(b"def a():\n    return 2\n\n\ndef b():\n    return 1\n")
    ingest_roots(gs=gs)
    assert not [e for e in gs.edges if e[2] == "CALLS"]


def test_full_sweep_leaves_other_banks_alone(repo):
    gs = FakeGraphStore()
    ingest_roots(bank="other", gs=gs)
    ingest_roots(bank="coding", gs=gs)
    assert {p["bank"] for p in gs.nodes.values()} == {"other", "coding"}


def test_partial_root_run_keeps_the_other_roots(tmp_path, monkeypatch):
    one, two = tmp_path / "one", tmp_path / "two"
    for root, name in ((one, "a.py"), (two, "b.py")):
        root.mkdir()
        (root / name).write_bytes(b"def f():\n    return 1\n")
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_ROOTS", f"{one},{two}")
    gs = FakeGraphStore()
    assert ingest_roots(gs=gs).full_sweep is True
    assert ingest_roots([str(one)], gs=gs).full_sweep is False
    assert _files(gs) == {"a.py", "b.py"}


@pytest.mark.parametrize("loss", ["missing", "empty"])
def test_lost_mount_does_not_wipe_the_graph(tmp_path, monkeypatch, loss):
    one, two = tmp_path / "one", tmp_path / "two"
    for root, name in ((one, "a.py"), (two, "b.py")):
        root.mkdir()
        (root / name).write_bytes(b"def f():\n    return 1\n")
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_ROOTS", f"{one},{two}")
    gs = FakeGraphStore()
    ingest_roots(gs=gs)
    (two / "b.py").unlink()
    if loss == "missing":
        two.rmdir()
    assert ingest_roots(gs=gs).full_sweep is False
    assert _files(gs) == {"a.py", "b.py"}


def test_unreadable_folder_falls_back_to_file_sweep(repo, monkeypatch):
    # Patched rather than chmod: the tests may run as root.
    import os

    sub = repo / "sub"
    sub.mkdir()
    (sub / "s.py").write_bytes(b"def s():\n    return 1\n")
    gs = FakeGraphStore()
    ingest_roots(gs=gs)
    real_scandir = os.scandir

    def scandir(path):
        if str(path) == str(sub):
            raise PermissionError(13, "denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    report = ingest_roots(gs=gs)
    assert report.full_sweep is False
    assert str(sub) in report.skipped
    assert _files(gs) == {"keep.py", "sub/s.py"}


def test_file_that_fails_to_parse_keeps_its_rows(repo, monkeypatch):
    from codegraph.parser import CodeParser

    (repo / "flaky.py").write_bytes(b"import numpy\n\n\ndef a():\n    return 1\n")
    gs = FakeGraphStore()
    ingest_roots(gs=gs)
    real_parse = CodeParser.parse_file

    def parse(self, src, file_rel):
        if file_rel == "flaky.py":
            raise OSError("read error")
        return real_parse(self, src, file_rel)

    monkeypatch.setattr(CodeParser, "parse_file", parse)
    report = ingest_roots(gs=gs)
    assert report.full_sweep is True
    assert _files(gs) == {"keep.py", "flaky.py"}
    assert _libraries(gs) == {"requests", "numpy"}


def test_file_grown_past_the_size_limit_keeps_its_rows(repo, monkeypatch):
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_MAX_FILE_KB", "1")
    big = repo / "big.py"
    big.write_bytes(b"import numpy\n\n\ndef a():\n    return b()\n\n\ndef b():\n    return 1\n")
    gs = FakeGraphStore()
    ingest_roots(gs=gs)
    big.write_bytes(big.read_bytes() + b"# pad\n" * 500)
    report = ingest_roots(gs=gs)
    assert report.full_sweep is True
    assert report.oversize_skipped == [str(big.resolve())]
    assert _files(gs) == {"keep.py", "big.py"}
    assert _libraries(gs) == {"requests", "numpy"}
    assert [e for e in gs.edges if e[2] == "CALLS"]
    big.unlink()
    ingest_roots(gs=gs)
    assert _files(gs) == {"keep.py"}


def test_failed_full_sweep_is_reported(repo, monkeypatch):
    gs = FakeGraphStore()

    def boom(*_a):
        raise RuntimeError("simulated FalkorDB failure")

    monkeypatch.setattr(gs, "_full_sweep", boom)
    assert ingest_roots(gs=gs).full_sweep is False


@pytest.mark.parametrize(
    "env,what",
    [
        ("LUMOGIS_CODEGRAPH_MAX_FILES", "source files"),
        ("LUMOGIS_CODEGRAPH_MAX_NODES", "nodes"),
        ("LUMOGIS_CODEGRAPH_MAX_EDGES", "edges"),
    ],
)
def test_total_limit_stops_before_any_write(repo, monkeypatch, env, what):
    gs = FakeGraphStore()
    ingest_roots(gs=gs)
    nodes, edges = dict(gs.nodes), dict(gs.edges)
    (repo / "more.py").write_bytes(b"import numpy\n\n\ndef m():\n    return 1\n")
    monkeypatch.setenv(env, "1")
    with pytest.raises(CodegraphLimitExceeded, match=f"more than 1 {what} .*{env}"):
        ingest_roots(gs=gs)
    assert (gs.nodes, gs.edges) == (nodes, edges)


def test_total_limit_is_inclusive_and_counts_distinct_rows(repo, monkeypatch):
    # Two files import requests: 2 modules + 2 functions + 1 Library, 2 edges.
    (repo / "two.py").write_bytes(b"import requests\n\n\ndef t():\n    return 1\n")
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_MAX_FILES", "2")
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_MAX_NODES", "5")
    monkeypatch.setenv("LUMOGIS_CODEGRAPH_MAX_EDGES", "2")
    report = ingest_roots(gs=FakeGraphStore())
    assert (report.files_parsed, report.components, report.edges) == (2, 5, 2)


@pytest.mark.parametrize(
    "fn,env,default",
    [
        ("get_codegraph_max_files", "LUMOGIS_CODEGRAPH_MAX_FILES", 20_000),
        ("get_codegraph_max_nodes", "LUMOGIS_CODEGRAPH_MAX_NODES", 200_000),
        ("get_codegraph_max_edges", "LUMOGIS_CODEGRAPH_MAX_EDGES", 400_000),
    ],
)
def test_total_limits_cannot_be_switched_off(monkeypatch, fn, env, default):
    import config

    monkeypatch.delenv(env, raising=False)
    assert getattr(config, fn)() == default
    for bad in ("0", "-1", "lots"):
        monkeypatch.setenv(env, bad)
        assert getattr(config, fn)() == default
    monkeypatch.setenv(env, "7")
    assert getattr(config, fn)() == 7


def _falkordb_or_skip():
    try:
        import config

        gs = config.get_graph_store()
        # Require a *real* store: the service conftest injects a MockGraphStore
        # (no create_node) for unit runs — that must not satisfy a DB-backed test.
        if gs is None or not hasattr(gs, "create_node") or not gs.ping():
            pytest.skip("real FalkorDB unavailable")
        return gs
    except Exception:
        pytest.skip("real FalkorDB unavailable")


@pytest.mark.integration
def test_reindex_is_idempotent_dbbacked(tmp_path):
    """DB-backed idempotency: re-index twice → identical node/edge counts.

    Mirrors arbitration R1 P1-6 — a mock with MERGE baked in cannot catch a real
    CREATE-vs-MERGE regression, so this runs against a live FalkorDB (skipped
    when none is reachable, e.g. local unit-only runs)."""
    gs = _falkordb_or_skip()
    (tmp_path / "a.py").write_bytes(b"def a():\n    return b()\n\n\ndef b():\n    return 1\n")
    r1 = ingest_roots([str(tmp_path)], "coding", gs=gs)
    r2 = ingest_roots([str(tmp_path)], "coding", gs=gs)
    assert r1.components == r2.components
    assert r1.edges == r2.edges


@pytest.mark.integration
def test_full_sweep_dbbacked(repo, monkeypatch):
    """The three full-sweep queries against a real FalkorDB (LUM-536)."""
    from codegraph.parser import CodeParser

    gs = _falkordb_or_skip()
    bank = f"lum536-{uuid.uuid4().hex[:8]}"

    def rows(cypher):
        return {tuple(r.values()) for r in gs.query(cypher, {"bank": bank})}

    try:
        (repo / "old.py").write_bytes(b"import numpy\n\n\ndef a():\n    return 1\n")
        (repo / "flaky.py").write_bytes(b"import attrs\n\n\ndef f():\n    return 1\n")
        (repo / "c.py").write_bytes(b"def a():\n    return b()\n\n\ndef b():\n    return 1\n")
        ingest_roots(bank=bank, gs=gs)

        (repo / "old.py").rename(repo / "new.py")
        (repo / "new.py").write_bytes(b"def a():\n    return 1\n")
        (repo / "c.py").write_bytes(b"def a():\n    return 2\n\n\ndef b():\n    return 1\n")
        real_parse = CodeParser.parse_file

        def parse(self, src, file_rel):
            if file_rel == "flaky.py":
                raise OSError("read error")
            return real_parse(self, src, file_rel)

        monkeypatch.setattr(CodeParser, "parse_file", parse)
        from graph.writer import _CODE_STRUCTURE_EVIDENCE_TYPE

        # A row of another bank in the same graph is not this run's to remove.
        gs.query(
            "CREATE (:Component {user_id: 'default', evidence_type: $t, bank: $b, "
            "ingest_run_id: 'old', file: 'theirs.py'})-[:DEPENDS_ON {evidence_type: $t, "
            "ingest_run_id: 'old'}]->(:Library {user_id: 'default', evidence_type: $t, "
            "bank: $b, ingest_run_id: 'old', name: 'theirlib'})",
            {"b": f"{bank}-other", "t": _CODE_STRUCTURE_EVIDENCE_TYPE},
        )
        assert ingest_roots(bank=bank, gs=gs).full_sweep is True
        other = gs.query(
            "MATCH (n:Component)-[:DEPENDS_ON]->(m:Library) WHERE n.bank = $bank "
            "RETURN n.file AS f, m.name AS m",
            {"bank": f"{bank}-other"},
        )
        assert other == [{"f": "theirs.py", "m": "theirlib"}]

        files = rows("MATCH (n:Component) WHERE n.bank = $bank RETURN DISTINCT n.file AS f")
        assert files == {("keep.py",), ("new.py",), ("flaky.py",), ("c.py",)}
        libs = rows("MATCH (n:Library) WHERE n.bank = $bank RETURN n.name AS l")
        assert libs == {("requests",), ("attrs",)}
        edges = rows(
            "MATCH (n)-[r]->(m) WHERE n.bank = $bank RETURN n.file AS f, type(r) AS t, m.name AS m"
        )
        assert edges == {
            ("keep.py", "DEPENDS_ON", "requests"),
            ("flaky.py", "DEPENDS_ON", "attrs"),
        }
    finally:
        for b in (bank, f"{bank}-other"):
            gs.query("MATCH (n) WHERE n.bank = $bank DETACH DELETE n", {"bank": b})
