# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services/entity_links.py`` — names of known entries inside an answer (LUM-1037).

The matcher is pure; the query shape is checked with a recording store (the SQL itself
runs against Postgres in ``tests/integration/test_chat_provenance_live.py``).
"""

from __future__ import annotations

import json
import logging
import random
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from auth import UserContext
from services.entity_links import EntryCandidate

import config
from services import entity_links as el

READER = "anna"
_FIXTURE = (
    Path(__file__).resolve().parents[2] / "clients/lumogis-web/tests/fixtures/entry-link-cases.json"
)


def _id() -> str:
    return str(uuid.uuid4())


def cand(
    name: str,
    *,
    kind: str = "PERSON",
    scope: str = "personal",
    owner: str = READER,
    aliases: tuple[str, ...] = (),
    eid: str | None = None,
) -> EntryCandidate:
    return EntryCandidate(
        entity_id=eid or _id(),
        name=name,
        aliases=aliases,
        entity_type=kind,
        scope=scope,
        owner_user_id=owner,
    )


def match(text: str, *cands: EntryCandidate) -> list[dict]:
    return el.match_entry_refs(text, list(cands), reader_id=READER)


def texts(refs: list[dict]) -> list[str]:
    return [r["text"] for r in refs]


# ── U1–U13 ───────────────────────────────────────────────────────────────────


def test_match_when_title_name_then_multi_token_text():
    c = cand("Dr. Meier")
    assert match("Ask Dr. Meier about it.", c) == [{"entity_id": c.entity_id, "text": "Dr. Meier"}]


def test_match_when_possessive_then_name_without_suffix():
    c = cand("Meier")
    assert texts(match("Meier's report", c)) == ["Meier"]


def test_match_when_single_word_lower_case_in_answer_then_no_link():
    c = cand("Apple", kind="ORG")
    assert match("an apple pie", c) == []
    assert texts(match("Apple shipped", c)) == ["Apple"]


def test_match_when_stored_single_word_is_lower_case_then_no_link():
    assert match("The boiler broke", cand("boiler", kind="CONCEPT")) == []


def test_match_when_multi_word_lower_case_concept_then_matches_case_insensitively():
    c = cand("boiler warranty", kind="CONCEPT")
    assert texts(match("the Boiler warranty ends", c)) == ["Boiler warranty"]


def test_match_when_alias_then_ref_to_entry_with_alias_text():
    c = cand("Margarethe Schmidt", aliases=("Grete",))
    assert match("Grete called", c) == [{"entity_id": c.entity_id, "text": "Grete"}]


def test_match_when_prefix_names_then_longest_wins():
    short, long_ = cand("Anna"), cand("Anna Schmidt")
    assert match("Anna Schmidt came", short, long_) == [
        {"entity_id": long_.entity_id, "text": "Anna Schmidt"}
    ]
    assert match("Anna came", short, long_) == [{"entity_id": short.entity_id, "text": "Anna"}]


def test_match_when_name_repeats_then_first_mention_only():
    c = cand("Meier")
    assert match("Meier said so. Meier left.", c) == [{"entity_id": c.entity_id, "text": "Meier"}]


def test_match_when_ambiguous_and_one_is_readers_own_then_own_wins():
    mine = cand("Anna", scope="personal", owner=READER)
    theirs = cand("Anna", scope="shared", owner="ben")
    assert [r["entity_id"] for r in match("Anna came", theirs, mine)] == [mine.entity_id]


def test_match_when_ambiguous_without_own_then_no_link():
    a = cand("Anna", scope="shared", owner="ben")
    b = cand("Anna", scope="shared", owner="carla")
    assert match("Anna came", a, b) == []


def test_match_when_ambiguous_longer_name_then_shorter_name_not_linked_inside_it():
    a = cand("Anna Schmidt", scope="shared", owner="ben")
    b = cand("Anna Schmidt", scope="shared", owner="carla")
    short = cand("Anna")
    assert match("Anna Schmidt came", a, b, short) == []


def test_match_when_code_link_or_url_then_masked_and_later_plain_mention_links():
    c = cand("Meier")
    for masked in (
        "```\nMeier\n```",
        "`Meier`",
        "[Meier](https://x.example)",
        "https://meier.example",
    ):
        assert match(masked, c) == [], masked
    got = match("`Meier` and [Meier](https://x.example) then Meier.", c)
    assert got == [{"entity_id": c.entity_id, "text": "Meier"}]


def test_match_when_too_short_or_too_many_tokens_then_skipped():
    assert match("Al came", cand("Al")) == []
    nine = " ".join(f"Name{i}" for i in range(9))
    assert match(nine, cand(nine)) == []


def test_match_when_many_names_then_capped_in_order_of_appearance():
    cands = [cand(f"Person{chr(65 + i % 26)}{chr(97 + i // 26)}x") for i in range(40)]
    text = " ".join(c.name for c in cands)
    got = match(text, *cands)
    assert len(got) == el.MAX_REFS == 12
    assert texts(got) == [c.name for c in cands[:12]]


# ── U14: work bound ──────────────────────────────────────────────────────────


class _CountingDict(dict):
    lookups = 0

    def get(self, key, default=None):
        type(self).lookups += 1
        return super().get(key, default)


def test_scan_when_large_input_then_at_most_max_tokens_lookups_per_answer_token():
    rng = random.Random(7)
    words = [f"word{i}" for i in range(400)]
    cands = [cand(f"{rng.choice(words)} {rng.choice(words)} Zed{i}") for i in range(5000)]
    text = " ".join(rng.choice(words) for _ in range(2000))
    index = _CountingDict(el._build_index(cands))
    _CountingDict.lookups = 0
    el._scan(text, index, READER)
    n_tokens = len(text.split())
    assert _CountingDict.lookups <= el.MAX_NAME_TOKENS * n_tokens

    # Same result as a brute-force reference on a 200-candidate subset.
    sub = cands[:200]
    sub_text = " ".join(f"{c.name}." for c in sub[:60]) + " " + text[:400]
    expected = []
    for c in sub:
        i = sub_text.casefold().find(c.name.casefold())
        if i >= 0:
            expected.append((i, c.entity_id))
    got = el.match_entry_refs(sub_text, sub, reader_id=READER)
    got_ids = {r["entity_id"] for r in got}
    # Every name the matcher sent is really in the text, and none the reference
    # can find with a clean boundary is missed except by the 12-ref cap.
    assert all(any(r["text"].casefold() == c.name.casefold() for c in sub) for r in got)
    assert got_ids <= {eid for _, eid in expected}
    assert len(got) == min(len({eid for _, eid in expected}), el.MAX_REFS)


# ── U15–U17, U18 ─────────────────────────────────────────────────────────────


def test_clean_saved_refs_when_stored_value_is_dirty_then_only_valid_items_survive():
    good = _id()
    assert el.clean_saved_refs(None) is None
    assert el.clean_saved_refs(json.dumps([{"entity_id": good, "text": "Meier"}])) == [
        {"entity_id": good, "text": "Meier"}
    ]
    dirty = [
        {"entity_id": good},
        {"text": "x"},
        {"entity_id": 5, "text": "x"},
        {"entity_id": good, "text": "y" * 201},
        {"entity_id": "x'; DROP", "text": "x"},
        "nope",
    ]
    assert el.clean_saved_refs(dirty) is None
    many = [{"entity_id": _id(), "text": f"N{i}"} for i in range(30)]
    assert len(el.clean_saved_refs(many)) == el.MAX_REFS
    assert el.clean_saved_refs("not json") is None


def test_find_entry_refs_when_candidate_load_raises_then_empty_and_logged_without_text(
    monkeypatch, caplog
):
    def boom(user):
        raise RuntimeError("db down secret-answer-text")

    monkeypatch.setattr(el, "load_candidates", boom)
    with caplog.at_level(logging.WARNING, logger="services.entity_links"):
        assert el.find_entry_refs(UserContext(user_id=READER), "Dr. Meier called") == []
    assert "RuntimeError" in caplog.text
    assert "Meier" not in caplog.text and "secret-answer-text" not in caplog.text


class _Recorder:
    def __init__(self, rows=None, fail_on=None):
        self.calls: list[tuple[str, tuple | None]] = []
        self.rows = rows or []

    def execute(self, sql, params=None):
        self.calls.append(("execute:" + sql, params))

    def fetch_all(self, sql, params=None):
        self.calls.append(("fetch_all:" + sql, params))
        return self.rows

    @contextmanager
    def transaction(self):
        self.calls.append(("begin", None))
        yield


def test_visible_entity_ids_when_empty_or_non_uuid_then_no_query(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(config, "get_metadata_store", lambda: rec)
    user = UserContext(user_id=READER)
    assert el.visible_entity_ids(user, []) == set()
    assert el.visible_entity_ids(user, ["x'; DROP", 5, None]) == set()
    assert rec.calls == []


def test_visible_entity_ids_when_ids_repeat_then_one_query_over_unique_ids(monkeypatch):
    a, b = _id(), _id()
    rec = _Recorder(rows=[{"entity_id": a}])
    monkeypatch.setattr(config, "get_metadata_store", lambda: rec)
    got = el.visible_entity_ids(
        UserContext(user_id=READER, allows_shared=True), [a, a, b.upper(), "junk"]
    )
    assert got == {a}
    assert len(rec.calls) == 1
    _, params = rec.calls[0]
    assert sorted(params[-1]) == sorted({a, b})


def test_load_candidates_when_called_then_query_shape_and_param_order(monkeypatch):
    rec = _Recorder(rows=[])
    monkeypatch.setattr(config, "get_metadata_store", lambda: rec)
    user = UserContext(user_id=READER, allows_shared=True)
    el.load_candidates(user)
    assert [c[0].split(":")[0] for c in rec.calls] == ["begin", "execute", "fetch_all"]
    # VERIFY-PLAN: updated to match implementation — the timeout is a bound parameter of
    # set_config(..., is_local=true) (same effect as SET LOCAL), not text built into the SQL.
    assert rec.calls[1] == ("execute:SELECT set_config('statement_timeout', %s, true)", ("2s",))
    sql, params = rec.calls[2]
    sql = " ".join(sql.split())
    assert "e.scope = 'personal' AND e.user_id = %s" in sql  # visible_filter
    assert "FROM entity_hidden h" in sql  # not_hidden_sql
    assert "is_staged IS NOT TRUE" in sql
    assert "NOT (e.published_from IS NOT NULL AND e.user_id = %s)" in sql
    assert sql.endswith("LIMIT %s")
    assert params == (READER, READER, READER, el.MAX_CANDIDATES)
    select = sql.split(" FROM ")[0]
    cols = [c.strip().split(" AS ")[-1].split(".")[-1] for c in select[len("SELECT ") :].split(",")]
    assert cols == ["entity_id", "name", "aliases", "entity_type", "scope", "user_id"]


# ── U19, U21–U23 ─────────────────────────────────────────────────────────────


def test_match_when_markup_or_punctuation_in_the_gap_then_no_link():
    c = cand("Dr. Meier")
    for text in ("Dr. **Meier**", "Dr\\. Meier", "Dr.,Meier", "Dr.\nMeier"):
        assert match(text, c) == [], text
    assert texts(match("Jean-Luc said", cand("Jean-Luc"))) == ["Jean-Luc"]
    assert texts(match("O'Brien's tab", cand("O'Brien"))) == ["O'Brien"]
    long_tokens = " ".join("x" * 70 for _ in range(3))
    assert match(long_tokens, cand(long_tokens)) == []


def test_match_when_stored_name_is_nfd_then_nfc_answer_matches_with_answer_text():
    stored = unicodedata.normalize("NFD", "Müller")
    answer = unicodedata.normalize("NFC", "Müller sagt")
    c = cand(stored)
    assert match(answer, c) == [{"entity_id": c.entity_id, "text": "Müller"}]


def test_match_when_kind_or_characters_cannot_link_then_skipped():
    assert match("Der Kessel ist kaputt", cand("Kessel", kind="CONCEPT")) == []
    assert texts(match("Der Kessel Garantie endet", cand("Kessel Garantie", kind="CONCEPT"))) == [
        "Kessel Garantie"
    ]
    assert texts(match("Apple shipped", cand("Apple", kind="ORG"))) == ["Apple"]
    assert texts(match("Umbau startet", cand("Umbau", kind="PROJECT"))) == ["Umbau"]
    for bad in ("Snake_Case Ltd", "Yahoo!", "A<B Corp"):
        assert match(f"{bad} called", cand(bad, kind="ORG")) == [], bad
    assert match("AT&T called", cand("AT&T", kind="ORG"))[0]["text"] == "AT&T"


def test_match_when_name_only_in_heading_or_html_then_heading_masked_tag_text_kept():
    a, b, m = cand("Bergmann"), cand("Anna"), cand("Meier")
    got = match("# Bergmann report\n\nAnna called <b>Meier</b>", a, b, m)
    assert texts(got) == ["Anna", "Meier"]


# ── U20: shared contract ─────────────────────────────────────────────────────


def _cases():
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c["name"])
def test_match_entry_refs_when_shared_fixture_case_then_refs_equal(case):
    cands = [
        EntryCandidate(
            entity_id=c["entity_id"],
            name=c["name"],
            aliases=tuple(c["aliases"]),
            entity_type=c["entity_type"],
            scope=c["scope"],
            owner_user_id=c["owner"],
        )
        for c in case["candidates"]
    ]
    assert el.match_entry_refs(case["markdown"], cands, reader_id=case["reader"]) == case["refs"]


# ── review fixes: bounded patterns, gap on the original text ─────────────────


def test_mask_when_hostile_input_then_linear_time():
    import time

    for hostile in ("x " + "`" * 20_000 + " y", "<a" * 20_000, "[" * 20_000, "<" + "a" * 20_000):
        started = time.perf_counter()
        el.match_entry_refs(hostile + " Meier", [cand("Meier")], reader_id=READER)
        assert time.perf_counter() - started < 1.0, hostile[:6]


def test_mask_code_spans_when_runs_pair_then_equal_length_runs_close():
    masked = el._mask_code_spans("a `b` c ``d`e`` f `g")
    assert masked == "a " + " " * 3 + " c " + " " * 7 + " f `g"


def test_scan_when_name_parts_are_split_by_masked_code_then_no_link_and_later_mention_links():
    c = cand("Acme Corp", kind="ORG", scope="shared", owner="ben")
    got = match("Acme`-`Corp then Acme Corp.", c)
    assert got == [{"entity_id": c.entity_id, "text": "Acme Corp"}]
    assert match("Acme`-`Corp only", c) == []


def test_scan_when_shorter_name_follows_a_repeated_longer_one_then_it_is_not_sent():
    corp, proj = (
        cand("Acme Corp", kind="ORG", scope="shared", owner="ben"),
        cand("Acme", kind="PROJECT"),
    )
    got = match("Acme Corp builds things. Acme Corp hired me for Acme.", corp, proj)
    assert got == [
        {"entity_id": corp.entity_id, "text": "Acme Corp"}
    ]  # the browser would misplace "Acme"
