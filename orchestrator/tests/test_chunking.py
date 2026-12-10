# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — structure-aware chunker, token-counter resolution, golden output."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import random
from unittest.mock import MagicMock

import pytest
from models.ingest import DocElement as E
from services.chunking import chunk_elements
from services.chunking import chunk_text
from services.chunking import fallback_counter
from services.chunking import resolve_token_counter
from tests.helpers.document_fixtures import require_module

from services import chunking

words = lambda s: len(s.split())  # noqa: E731 - deterministic test counter


def H(text, level=1):
    return E(kind="heading", text=text, level=level)


def P(text, page=None):
    return E(kind="paragraph", text=text, page=page)


def L(text, page=None):
    return E(kind="list_item", text=text, page=page)


def T(rows, page=None):
    return E(kind="table", rows=tuple(tuple(r) for r in rows), page=page)


def test_never_splits_table_row():
    rows = [("H1", "H2", "H3")] + [(f"a{i}", "b c", "d e") for i in range(60)]
    chunks = chunk_elements([T(rows)], words, max_tokens=40)
    assert len(chunks) > 3
    seen = []
    for i, c in enumerate(chunks):
        lines = c.text.splitlines()
        assert (
            lines[0] == "| H1 | H2 | H3 |" and lines[1] == "| --- | --- | --- |"
        )  # header repeats
        for ln in lines[2:]:
            assert ln.startswith("| a") and ln.endswith("|") and ln.count("|") == 4
            seen.append(ln)
    assert len(seen) == 60 and len(set(seen)) == 60


def test_never_splits_list_item():
    items = [f"alpha beta gamma delta e{i}" for i in range(30)]
    chunks = chunk_elements([L(t) for t in items], words, max_tokens=20)
    joined = [ln for c in chunks for ln in c.text.splitlines()]
    assert sorted(joined) == sorted("- " + t for t in items)


def test_heading_path_in_embed_text_only():
    c = chunk_elements([H("Guide", 1), H("Setup", 2), P("Install it.")], words)[0]
    assert c.text == "# Guide\n## Setup\n\nInstall it."
    assert c.embed_text == "Guide > Setup\n\n" + c.text
    assert c.heading_path == ("Guide", "Setup")
    assert "Guide > Setup" not in c.text


def test_heading_lines_stored_once():
    els = [H("H1", 1)] + [P(" ".join(f"w{i}x{j}" for j in range(20))) for i in range(40)]
    chunks = chunk_elements(els, words, max_tokens=250)
    assert len(chunks) >= 3
    assert sum(c.text.count("# H1") for c in chunks) == 1
    assert chunks[0].text.startswith("# H1")
    # a heading directly followed by a deeper heading has its line in the first chunk after it
    c = chunk_elements([H("Title", 1), H("Sub", 2), P("body")], words)
    assert c[0].text.splitlines()[:2] == ["# Title", "## Sub"]
    # a trailing heading with no content is still stored, once (LUM-1052)
    trailing = chunk_elements([P("a b"), H("Trailing")], words)
    assert sum(x.text.count("# Trailing") for x in trailing) == 1


def test_budget_precedence_wide_header_long_prefix(caplog):
    heads = [H("x" * 200 + str(i), i + 1) for i in range(6)]
    cols = tuple(f"col{i}" for i in range(64))
    rows = [cols] + [tuple(f"v{r}_{i}" for i in range(64)) for r in range(5)]
    with caplog.at_level(logging.INFO):
        chunks = chunk_elements([*heads, T(rows)], words, max_tokens=128)
    assert chunks  # terminates
    for c in chunks:
        assert c.oversized or words(c.embed_text) + 2 <= 128
    assert sum("chunking_budget_reduced" in r.message for r in caplog.records) <= 1


def test_table_cost_counts_rendered_markdown():
    pipes = lambda s: s.count("|") + s.count("-") + len(s.split())  # noqa: E731
    rows = [("h", "i")] + [("a", "b")] * 12
    chunks = chunk_elements([T(rows)], pipes, max_tokens=60)
    assert len(chunks) > 1  # fits by cell text, not once pipes and dashes count
    for c in chunks:
        assert pipes(c.embed_text) + 2 <= 60


def _random_elements(rng):
    out = []
    for _ in range(rng.randint(1, 25)):
        kind = rng.choice(["h", "p", "l", "t", "t"])
        if kind == "h":
            out.append(
                H(rng.choice(["Intro", "Deep " * rng.randint(1, 40), "Part"]), rng.randint(1, 6))
            )
        elif kind == "p":
            n = rng.randint(1, 120)
            out.append(
                P(
                    " ".join(
                        rng.choice(["alpha", "be.", "supercalifragilistic", "x"]) for _ in range(n)
                    )
                )
            )
        elif kind == "l":
            out.append(L(" ".join("item" for _ in range(rng.randint(1, 30)))))
        else:
            cols = rng.randint(1, 40)
            out.append(
                T(
                    [tuple(f"c{c}" for c in range(cols))]
                    + [tuple(f"v{r}{c}" for c in range(cols)) for r in range(rng.randint(0, 8))]
                )
            )
    return out


def _subword(s):
    return sum(math.ceil(len(w) / 4) for w in s.split()) + sum(1 for ch in s if ch in ".,;:|-")


def _source_words(e):
    if e.kind == "table":
        return [w for r in e.rows or () for c in r for w in str(c).split()]
    return e.text.split()


def _assert_all_words_survive(els, chunks):
    """Every word of every element is a whole token of some ``Chunk.text`` (LUM-1052).

    Tokens, not substrings: a substring check passes a lost ``c1`` when ``c10``
    survives. A Markdown table stores a cell ``a|b`` as ``a\\|b``, so that escape
    is undone before comparing.
    """
    tokens = set(" ".join(c.text for c in chunks).replace("\\|", "|").split())
    for e in els:
        for w in _source_words(e):
            assert w in tokens, f"{e.kind} lost the word {w!r}"


@pytest.mark.parametrize("counter", [words, _subword])
def test_chunker_property_random_elements(counter):
    for seed in range(300):
        rng = random.Random(seed)
        els = _random_elements(rng)
        mt = rng.choice([16, 32, 64, 128, 256, 512])
        chunks = chunk_elements(els, counter, max_tokens=mt)
        units = sum(1 for e in els if e.kind in ("paragraph", "list_item")) + sum(
            len(e.rows or ()) for e in els if e.kind == "table"
        )
        n_words = sum(
            len((e.text or " ".join(" ".join(r) for r in e.rows or ())).split()) for e in els
        )
        assert len(chunks) <= units + n_words + 1
        for c in chunks:
            assert c.text.strip()
            if not c.oversized:
                assert counter(c.embed_text) + 2 <= mt, (seed, mt)
        _assert_all_words_survive(els, chunks)


def _serialise(chunks):
    return json.dumps(
        [[c.text, c.embed_text, c.page_start, c.page_end, list(c.heading_path)] for c in chunks],
        sort_keys=True,
    )


def _golden_fixture():
    return [
        H("Handbook", 1),
        P("Welcome to the handbook. It covers terms, events and rules.", 1),
        H("Events", 2),
        T([("Event", "Date"), ("Sports day", "Friday 14 June 2026"), ("Fair", "Saturday")], 1),
        H("Notes", 2),
        L("Bring water", 2),
        L("Wear a hat", 2),
        P(
            " ".join(f"internationalization{i % 3} tokenization, unbelievable." for i in range(60)),
            2,
        ),
        H("Signatures", 2),  # a closing heading with nothing after it (LUM-1052)
    ]


# Bump services.ingest.INGEST_VERSION AND both constants below when chunk output changes.
EXPECTED_INGEST_VERSION = 3
GOLDEN_WORD_COUNTER_SHA256 = "e691a298d6471fe99b7e2460a5b577ea6c2c97b9ef7d980fbbf96693f0c2fa19"
GOLDEN_WORDPIECE_SHA256 = "f5f918f9d419fbd3b97b5ede477c5cb71ff77148f1bf86238e0a4c2940c13501"


def _wordpiece_counter():
    import json as _json
    import pathlib
    from unittest import mock

    import adapters.ollama_embedder as oe

    fx = _json.loads(
        (pathlib.Path(__file__).parent / "fixtures" / "ollama_bert_vocab_excerpt.json").read_text()
    )

    class R:
        status_code = 200

        def json(self):
            return {"model_info": fx["model_info"]}

    with mock.patch.object(oe.httpx, "post", return_value=R()):
        return oe.OllamaEmbedder("http://x", "m").token_counter()


def test_chunker_golden_output_pins_ingest_version():
    require_module("tokenizers")  # VERIFY-PLAN: fail, not skip, in CI (plan: require_module)
    from services import ingest

    assert ingest.INGEST_VERSION == EXPECTED_INGEST_VERSION
    h1 = hashlib.sha256(
        _serialise(chunk_elements(_golden_fixture(), words, max_tokens=40)).encode()
    ).hexdigest()
    wp = _wordpiece_counter()
    h2 = hashlib.sha256(
        _serialise(chunk_elements(_golden_fixture(), wp, max_tokens=40)).encode()
    ).hexdigest()
    assert (h1, h2) == (GOLDEN_WORD_COUNTER_SHA256, GOLDEN_WORDPIECE_SHA256), (
        "chunk output changed: bump services.ingest.INGEST_VERSION and update both constants "
        f"(now {h1!r}, {h2!r})"
    )


def test_budget_counts_embed_text_and_specials():
    els = [
        H("Section heading words", 1),
        P("one two three four five six seven eight"),
        P("nine ten"),
    ]
    for c in chunk_elements(els, words, max_tokens=12):
        assert words(c.embed_text) + 2 <= 12 or c.oversized


def test_small_sibling_sections_merge():
    els = [H("H1", 1), H("A", 2), P("a b c d e"), H("B", 2), P("f g h i j")]
    chunks = chunk_elements(els, words)
    assert len(chunks) == 1
    assert chunks[0].heading_path == ("H1",)
    lines = chunks[0].text.splitlines()
    assert "## A" in lines and "## B" in lines


def test_no_merge_across_parents():
    els = [H("P1", 1), H("A", 2), P("a b c"), H("P2", 1), H("B", 2), P("d e f")]
    assert len(chunk_elements(els, words)) == 2


def test_oversized_paragraph_splits_with_overlap():
    para = " ".join(f"w{i}" for i in range(300))
    chunks = chunk_elements([P(para)], words, max_tokens=100)
    assert len(chunks) >= 3
    for a, b in zip(chunks, chunks[1:]):
        wa, wb = a.text.split(), b.text.split()
        shared = 0
        while shared < min(len(wa), len(wb)) and wa[-(shared + 1) :] != wb[: shared + 1]:
            shared += 1
        # find the largest k with wa[-k:] == wb[:k]
        k = max((k for k in range(1, min(len(wa), len(wb))) if wa[-k:] == wb[:k]), default=0)
        assert 0 < k <= chunking.OVERLAP_TOKENS


def test_pages_span():
    c = chunk_elements([P("a b", 2), P("c d", 3)], words)[0]
    assert (c.page_start, c.page_end) == (2, 3)
    c = chunk_elements([P("a b"), P("c d")], words)[0]
    assert (c.page_start, c.page_end) == (None, None)


def test_chunk_text_wrapper_compat():
    assert chunk_text("") == []
    out = chunk_text("a. b.\n\nc")
    assert isinstance(out, list) and all(isinstance(x, str) for x in out)
    from services.ingest import chunk_text as reexported

    assert reexported is chunk_text


def test_resolve_token_counter_falls_back_for_magicmock(monkeypatch, caplog):
    monkeypatch.setattr(chunking, "_fallback_warned", False)
    with caplog.at_level(logging.WARNING):
        assert resolve_token_counter(MagicMock()) is fallback_counter
        assert resolve_token_counter(MagicMock()) is fallback_counter
    assert sum("chunking_token_counter_fallback" in r.message for r in caplog.records) == 1


def test_resolve_token_counter_uses_embedder_counter():
    class Emb:
        def token_counter(self):
            return len

    assert resolve_token_counter(Emb()) is len


@pytest.mark.parametrize("bad", [lambda: True, lambda: "3", lambda: None])
def test_resolve_token_counter_rejects_bad_counters(bad):
    class Emb:
        def token_counter(self):
            v = bad()
            return (lambda s: v) if v is not None else None

    assert resolve_token_counter(Emb()) is fallback_counter

    class Raising:
        def token_counter(self):
            raise RuntimeError("boom")

    assert resolve_token_counter(Raising()) is fallback_counter


def test_fallback_counter_factor():
    tiktoken = require_module("tiktoken")  # VERIFY-PLAN: fail, not skip, in CI
    try:
        enc = tiktoken.get_encoding("cl100k_base")
    except Exception:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            raise
        pytest.skip("cl100k encoding not available offline")
    assert fallback_counter("hello world") == math.ceil(len(enc.encode("hello world")) * 1.25)


def test_heading_path_bounds():
    els = [H("h" * 500 + str(i), min(i + 1, 6)) for i in range(10)] + [P("text here")]
    c = chunk_elements(els, words)[0]
    assert len(c.heading_path) <= 6
    assert all(len(h) <= 200 for h in c.heading_path)


def test_heading_only_document_still_yields_a_chunk():
    chunks = chunk_elements([H("School term", 1), H("Events", 2)], words)
    assert [c.text for c in chunks] == ["# School term\n## Events"]
    assert chunk_elements([], words) == []


def test_oversized_sentence_under_pending_headings_is_cut_to_fit():
    # VERIFY-PLAN LUM-972: sentences were sized against the later pieces' budget,
    # so one that fit those but not the first piece (which also carries the pending
    # heading lines) came out whole and over budget, flagged oversized.
    els = [H("Head " + "x " * 20, 1), H("Sub " + "y " * 20, 2), P(" ".join(["w"] * 61))]
    chunks = chunk_elements(els, words, max_tokens=120)
    for c in chunks:
        assert not c.oversized
        assert words(c.embed_text) + 2 <= 120
    assert " ".join(c.text for c in chunks).count("w") >= 61


# --- LUM-1052: no source text is dropped -----------------------------------


def _joined(chunks):
    return "\n".join(c.text for c in chunks)


def _assert_within_budget(chunks, max_tokens, counter=words):
    for c in chunks:
        if not c.oversized:
            assert counter(c.embed_text) + 2 <= max_tokens


def test_wide_table_header_is_indexed():
    els = [T([("HA", "HB", "HC", "HD"), ("e", "f", "g", "h"), ("i", "j", "k", "l")])]
    chunks = chunk_elements(els, words, max_tokens=32)
    text = _joined(chunks)
    assert "| --- |" not in text  # the header is too wide to repeat: rows became paragraphs
    assert text.count("HA | HB | HC | HD") == 1
    assert text.index("HA | HB | HC | HD") < text.index("e | f | g | h")
    _assert_all_words_survive(els, chunks)


def test_oversized_row_keeps_header_repeat_on():
    els = [T([("HDRC", "y"), ("w " * 90, "q")])]
    chunks = chunk_elements(els, words, max_tokens=64)
    first_with_row = next(c for c in chunks if "w" in c.text.split())
    assert "HDRC" in first_with_row.text.split()
    _assert_all_words_survive(els, chunks)
    _assert_within_budget(chunks, 64)


def test_oversized_row_keeps_header_repeat_off(caplog):
    # The exploration's two-table recipe: the 12-column header makes the section's
    # largest header too costly to repeat (repeat_header=False) while the narrow
    # second table's own header is small enough that it is not converted to
    # paragraphs. Its oversized row must still carry that header.
    els = [
        H("Sec"),
        T([tuple(f"c{i}" for i in range(12)), tuple("v" for _ in range(12))]),
        T([("NARROWHDR", "b"), ("z " * 90, "q")]),
    ]
    with caplog.at_level(logging.INFO):
        chunks = chunk_elements(els, words, max_tokens=64)
    assert sum("chunking_budget_reduced" in r.message for r in caplog.records) == 1
    text = _joined(chunks)
    assert "| NARROWHDR | b |" not in text
    assert "NARROWHDR | b" in text
    _assert_all_words_survive(els, chunks)
    _assert_within_budget(chunks, 64)


def test_later_oversized_row_carries_header_when_repeating():
    els = [T([("HDRC", "y"), ("a", "b"), ("w " * 90, "q")])]
    chunks = chunk_elements(els, words, max_tokens=64)
    first_with_row = next(c for c in chunks if "w" in c.text.split())
    assert "HDRC" in first_with_row.text.split()


def test_later_oversized_row_has_no_header_when_not_repeating():
    # Same recipe as above for repeat_header=False. The header is already stored
    # with the table's first row, so the later split row does not repeat it.
    els = [
        H("Sec"),
        T([tuple(f"c{i}" for i in range(12)), tuple("v" for _ in range(12))]),
        T([("NARROWHDR", "b"), ("a", "b"), ("z " * 90, "q")]),
    ]
    chunks = chunk_elements(els, words, max_tokens=64)
    assert _joined(chunks).split().count("NARROWHDR") == 1
    _assert_all_words_survive(els, chunks)


def test_trailing_heading_is_indexed():
    chunks = chunk_elements([P("body"), H("SENTINELTAIL Appendix")], words)
    holding = [c for c in chunks if "# SENTINELTAIL Appendix" in c.text]
    assert len(holding) == 1
    assert holding[0].heading_path == ("SENTINELTAIL Appendix",)
    # after small siblings under the same parent
    els = [H("Doc"), P("a b"), H("A", 2), P("c"), H("Signatures", 2)]
    assert _joined(chunk_elements(els, words)).count("## Signatures") == 1


def test_more_than_six_pending_headings_kept_in_order():
    heads = [H(f"HEAD{i}", min(i + 1, 6)) for i in range(8)]
    for els in ([*heads, P("x")], heads):  # with a body, and headings only
        chunks = chunk_elements(els, words)
        tokens = _joined(chunks).split()
        names = [f"HEAD{i}" for i in range(8)]
        assert [t for t in tokens if t.startswith("HEAD")] == names
        assert all(len(c.heading_path) <= 6 for c in chunks)


def test_heading_lines_over_half_budget_kept():
    els = [H("BIGONE " + "a " * 29), H("SECOND " + "b " * 29, 2), P("body")]
    chunks = chunk_elements(els, words, max_tokens=100)
    text = _joined(chunks)
    assert text.index("BIGONE") < text.index("SECOND") < text.index("body")
    assert not any(c.oversized for c in chunks)
    _assert_all_words_survive(els, chunks)
    _assert_within_budget(chunks, 100)


def test_long_heading_stored_in_full_path_truncated():
    title = " ".join(f"LONGW{i}" for i in range(60))
    assert len(title) > 200
    els = [H(title), P("body")]
    chunks = chunk_elements(els, words)
    _assert_all_words_survive(els, chunks)
    assert all(len(h) <= 200 for c in chunks for h in c.heading_path)
    # the path really was cut (VERIFY-PLAN: proves the stored line, not the path, kept LONGW59)
    assert any(len(h) == 200 and h.endswith("…") for c in chunks for h in c.heading_path)


def test_converted_row_uses_source_cells():
    header = tuple(f"col{i}" for i in range(12))
    row = ("a|b",) + tuple(f"v{i}" for i in range(1, 12))
    chunks = chunk_elements([T([header, row])], words, max_tokens=20)
    text = _joined(chunks)
    assert "| --- |" not in text  # VERIFY-PLAN: the wide table really was converted
    assert "a|b" in text
    assert "a\\ |" not in text


def test_split_row_uses_source_cells():
    els = [T([("HDRC", "y"), ("w " * 90 + "a|b", "q")])]
    text = _joined(chunk_elements(els, words, max_tokens=64))
    assert "a|b" in text.split()
    assert "a\\ |" not in text


def test_empty_header_adds_no_junk_chunk():
    els = [T([("",) * 12, tuple(f"v{i}" for i in range(12))])]
    chunks = chunk_elements(els, words, max_tokens=20)
    assert all(c.text.strip(" |") for c in chunks)
    _assert_all_words_survive(els, chunks)


@pytest.mark.parametrize("counter", [words, _subword])
def test_all_words_survive_random_elements(counter):
    """The chunker's contract: no source word vanishes, whatever the budget."""
    for seed in range(2000):
        rng = random.Random(seed)
        els = _random_elements(rng)
        mt = rng.choice([16, 32, 64, 128, 256, 512])
        chunks = chunk_elements(els, counter, max_tokens=mt)
        _assert_all_words_survive(els, chunks)
        _assert_within_budget(chunks, mt, counter)
