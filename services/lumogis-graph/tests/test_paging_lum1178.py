# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Paged graph scans (LUM-1178): FalkorDB cuts a result without saying so."""

import pytest
from graph import paging


class _Capped:
    """A store that returns at most ``cap`` rows per query, like ``RESULTSET_SIZE``."""

    def __init__(self, ids, cap=10_000, fail_after=None):
        self.ids, self.cap, self.fail_after = ids, cap, fail_after
        self.queries: list[tuple[str, dict]] = []

    def query(self, cypher, params=None):
        self.queries.append((cypher, params))
        if self.fail_after is not None and len(self.queries) > self.fail_after:
            raise RuntimeError("graph down")
        later = [i for i in self.ids if i > params["after"]]
        return [{"page_id": i} for i in later[: min(params["n"], self.cap)]]


def _ids(rows):
    return [r["page_id"] for r in rows]


@pytest.mark.parametrize("cap", [10_000, 3], ids=["page", "cap-below-page"])
def test_reads_every_row_until_an_empty_page(monkeypatch, cap):
    monkeypatch.setattr(paging, "PAGE_SIZE", 4)
    gs = _Capped([0, 2, 3, 5, 8, 9, 11, 12, 20, 21], cap=cap)

    rows = paging.read_all(gs, "MATCH (n)", "n.x AS x", by="n")

    assert _ids(rows) == gs.ids
    assert len(gs.queries) == (4 if cap > 3 else 5)


def test_page_size_stays_below_the_image_cap():
    assert paging.PAGE_SIZE == 5000


@pytest.mark.parametrize(
    "match,expected",
    [
        ("MATCH (a)-[r]->(b)", "MATCH (a)-[r]->(b) WHERE id(r) > $after "),
        ("MATCH (a)-[r]->(b) WHERE a.u = $uid ", "WHERE a.u = $uid AND id(r) > $after "),
    ],
    ids=["no-where", "where"],
)
def test_the_query_walks_by_id_and_keeps_the_parameters(match, expected):
    gs = _Capped([])

    paging.read_all(gs, match, "a.x AS x", by="r", params={"uid": "u"})

    cypher, params = gs.queries[0]
    assert expected in cypher
    assert cypher.endswith("RETURN a.x AS x, id(r) AS page_id ORDER BY id(r) LIMIT $n")
    assert params == {"uid": "u", "after": -1, "n": 5000}


def test_a_failing_page_raises_instead_of_returning_a_part():
    gs = _Capped([1, 2], cap=1, fail_after=1)

    with pytest.raises(RuntimeError):
        paging.read_all(gs, "MATCH (n)", "n.x AS x", by="n")
