# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1008 — the pure helpers of the opt-in model evaluation scripts.

``scripts/eval/default_model_eval.py`` measures a local Ollama model (memory, entity
extraction, time to first token); ``chat_injection_eval.py`` gains ``strip_think``. Both are
scripts, not a package, so they are loaded by path. Nothing here opens a socket; the only
Core module reached is ``services.llm_json`` (pure parsing, via ``reply_stats``, LUM-1063).
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
EVAL_DIR = REPO / "scripts" / "eval"
SMOKE_DOC = REPO / "scripts" / "release" / "smoke" / "fixtures" / "smoke-document.txt"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, EVAL_DIR / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def dme():
    import sys

    # The script puts its own directory on sys.path when it loads; restore the whole list
    # so scripts/eval/ does not stay importable for the rest of the session.
    saved = list(sys.path)
    sys.path.insert(0, str(EVAL_DIR))
    try:
        return _load("default_model_eval")
    finally:
        sys.path[:] = saved


@pytest.fixture(scope="module")
def doc_text() -> str:
    return SMOKE_DOC.read_text(encoding="utf-8")


def test_ollama_root_strips_v1(dme):
    assert dme.ollama_root("http://127.0.0.1:11500/v1") == "http://127.0.0.1:11500"
    assert dme.ollama_root("http://127.0.0.1:11500/v1/") == "http://127.0.0.1:11500"
    assert dme.ollama_root("http://127.0.0.1:11500/") == "http://127.0.0.1:11500"


def test_parse_refusal_gib_reads_figure(dme):
    msg = "model requires more system memory (5.3 GiB) than is available (2.8 GiB)"
    assert dme.parse_refusal_gib(msg) == 5.3
    body = '{"error":"model requires more system memory (2.7 GiB) than is available (2.6 GiB)"}'
    assert dme.parse_refusal_gib(body) == 2.7


def test_parse_refusal_gib_none_for_other_errors(dme):
    assert dme.parse_refusal_gib("model 'x' not found") is None
    assert dme.parse_refusal_gib("") is None


def test_parse_ps_size_matches_name_and_latest(dme):
    ps = {"models": [{"name": "llama3.2:3b", "size": 2900000000, "size_vram": 0}]}
    assert dme.parse_ps_size(ps, "llama3.2:3b") == (2900000000, 0)
    assert dme.parse_ps_size(
        {"models": [{"name": "foo:latest", "size": 5, "size_vram": 1}]}, "foo"
    ) == (
        5,
        1,
    )
    assert dme.parse_ps_size(ps, "other:1b") is None
    assert dme.parse_ps_size({"models": []}, "llama3.2:3b") is None


def test_parse_docker_mem_units(dme):
    assert dme.parse_docker_mem("1.5GiB / 7.6GiB") == 1610612736
    assert dme.parse_docker_mem("512MiB / 7.6GiB") == 536870912
    assert dme.parse_docker_mem("900kB / 1GiB") == 900000
    assert dme.parse_docker_mem("garbage") is None
    assert dme.parse_docker_mem("") is None


def test_build_prefill_reaches_target_and_starts_with_nonce(dme):
    def estimate(text: str) -> int:
        return len(text) // 4

    system, messages = dme.build_prefill_messages(7000, "run-abc123", estimate)
    total = estimate(system) + sum(estimate(m["content"]) for m in messages)
    assert total >= 7000
    assert "run-abc123" in system.splitlines()[0]
    assert messages[-1] == {"role": "user", "content": dme.PREFILL_QUESTION}
    history = messages[:-1]
    assert [m["role"] for m in history] == ["user", "assistant"] * (len(history) // 2)
    other, _ = dme.build_prefill_messages(7000, "run-zzz999", estimate)
    assert system[:50] != other[:50]


def test_score_extraction_counts(dme, doc_text):
    names = ["Maren Voss", "Tobias", "Port Elowen", "Lighthouse Keeper", "Atlantis"]
    out = dme.score_extraction(names, doc_text)
    assert out["found"] == 3
    assert out["extra"] == 2
    assert out["not_in_doc"] == 1
    assert sorted(out["found_names"]) == ["Maren Voss", "Port Elowen", "Tobias Hale"]


def test_score_extraction_case_and_whitespace(dme, doc_text):
    out = dme.score_extraction(
        ["  maren   voss ", "COUNCILLOR PRIYA ANAND", "Maren Voss"], doc_text
    )
    assert out["found"] == 2
    assert out["extra"] == 0


def test_expected_entities_occur_in_smoke_document(dme, doc_text):
    lowered = doc_text.lower()
    for name, tokens in dme.EXPECTED_ENTITIES.items():
        assert name.lower() in " ".join(lowered.split())
        for token in tokens:
            assert re.search(rf"\b{token}\b", lowered), (name, token)


def test_strip_think():
    import sys

    sys.path.insert(0, str(EVAL_DIR))
    try:
        cie = _load("chat_injection_eval")
    finally:
        sys.path.remove(str(EVAL_DIR))
    text, removed = cie.strip_think("<think>a\nb</think>\nAnswer")
    assert text == "Answer" and removed > 0
    assert cie.strip_think("<THINK>x</THINK>Hi")[0] == "Hi"
    assert cie.strip_think("<think>still going")[0] == ""
    assert cie.strip_think("plain answer") == ("plain answer", 0)


def test_score_extraction_no_partial_word_credit(dme, doc_text):
    out = dme.score_extraction(["Port", "Ana", "Street", "Elowen"], doc_text)
    assert out["found"] == 1
    assert out["extra"] == 3


def test_prefill_size_ok(dme):
    assert dme.prefill_size_ok(None) is False
    assert dme.prefill_size_ok(6499) is False
    assert dme.prefill_size_ok(6500) is True
    assert dme.prefill_size_ok(7892) is True
    assert dme.prefill_size_ok(7893) is False
    assert dme.prefill_size_ok(7500, max_tokens=1000) is False


def test_summary_counts_a_timed_out_prefill_as_over_300_s(dme, tmp_path):
    rows = [
        {
            "label": "big",
            "model": "m",
            "mode": "prefill",
            "run": 0,
            "cold": True,
            "timeout": True,
            "over_timeout_stream": True,
            "over_timeout_nonstream": True,
            "seconds": 900.0,
        }
    ]
    (tmp_path / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    dme.summarize(tmp_path, {})
    line = next(
        row for row in (tmp_path / "summary.md").read_text().splitlines() if row.startswith("| big")
    )
    cells = [c.strip() for c in line.strip("|").split("|")]
    assert cells[1] == "0/1 (1 timed out)"
    assert cells[8] == "1" and cells[9] == "1"  # over 300 s: streamed, non-streamed


# -- LUM-1063: --temperature, reply_stats and the extract summary -----------------------


class _Inner:
    """Records the kwargs ``_Capturing`` forwards; replies like an adapter would."""

    def __init__(self) -> None:
        self.kwargs: list[dict] = []

    def chat(self, *a, **k):
        self.kwargs.append(k)
        return SimpleNamespace(text="[]", stop_reason="stop")


def test_capturing_temperature_none_strips_it(dme):
    inner = _Inner()
    cap = dme._Capturing(inner, temperature="none")
    cap.chat(messages=[], temperature=0.2)
    assert "temperature" not in inner.kwargs[0]
    assert cap.sent_temperatures == [None]


def test_capturing_temperature_number_overrides_and_prod_passes_through(dme):
    inner = _Inner()
    over = dme._Capturing(inner, temperature=0.7)
    over.chat(messages=[], temperature=0.2)
    assert inner.kwargs[0]["temperature"] == 0.7
    assert over.sent_temperatures == [0.7]

    inner = _Inner()
    prod = dme._Capturing(inner, temperature="prod")
    prod.chat(messages=[], temperature=0.2)
    prod.chat(messages=[], temperature=0.2)
    assert [k["temperature"] for k in inner.kwargs] == [0.2, 0.2]
    assert prod.sent_temperatures == [0.2, 0.2]


def test_parse_temperature_arg(dme):
    assert dme.parse_temperature_arg("prod") == "prod"
    assert dme.parse_temperature_arg("none") == "none"
    assert dme.parse_temperature_arg("0.2") == 0.2
    assert dme.parse_temperature_arg("0") == 0.0
    for bad in ("hot", "-1", "3"):
        with pytest.raises(ValueError):
            dme.parse_temperature_arg(bad)


def test_reply_stats_counts_salvageable_as_malformed(dme):
    assert dme.reply_stats(["sorry", "[]"]) == {
        "first_reply_malformed": True,
        "replies": 2,
        "malformed_replies": 1,
    }
    # A fenced array is well-formed, as in production.
    assert dme.reply_stats(["```json\n[]\n```"])["first_reply_malformed"] is False
    assert dme.reply_stats([]) == {
        "first_reply_malformed": False,
        "replies": 0,
        "malformed_replies": 0,
    }
    # The salvage would keep {"name": "A"}, but the model still got the reply wrong.
    assert dme.reply_stats(['[{"name": "A"}, {"name"'])["first_reply_malformed"] is True


def _extract_row(label: str, run: int, kept: int, **extra) -> dict:
    return {
        "label": label,
        "model": "m",
        "mode": "extract",
        "run": run,
        "seconds": 10.0,
        "score": {"found": 5, "extra": 0, "not_in_doc": 0},
        "truncated": False,
        "parse_failed": False,
        "discarded": 0,
        "staged": 0,
        "kept": kept,
        "over_timeout": False,
    } | extra


def test_summary_extract_row_counts_malformed_first_replies_and_kept_median(dme, tmp_path):
    rows = [
        _extract_row(
            "new", 0, 4, cold=True, first_reply_malformed=True, replies=2, malformed_replies=1
        )
        | {"sent_temperatures": [0.2, 0.2]},
        _extract_row(
            "new", 1, 6, cold=False, first_reply_malformed=True, replies=2, malformed_replies=2
        ),
        _extract_row(
            "new", 2, 7, cold=False, first_reply_malformed=False, replies=1, malformed_replies=0
        )
        | {"truncated": True, "sent_temperatures": [0.2]},
        _extract_row("old", 0, 3),  # a LUM-1008 record: none of the LUM-1063 fields
    ]
    (tmp_path / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    dme.summarize(tmp_path, {})
    text = (tmp_path / "summary.md").read_text().splitlines()
    header = next(row for row in text if row.startswith("| label | runs | found/7"))
    cols = [c.strip() for c in header.strip("|").split("|")]

    def cells(label):
        line = next(row for row in text if row.startswith(f"| {label} |"))
        return dict(zip(cols, (c.strip() for c in line.strip("|").split("|"))))

    new, old = cells("new"), cells("old")
    assert new["first reply malformed (n/runs)"] == "2/3"
    assert new["malformed replies (n/all)"] == "3/5"
    assert new["kept median"] == "6.0"
    assert new["cold (n/runs)"] == "1/3"
    assert new["truncated (n/runs)"] == "1/3"
    assert new["sent temperatures"] == "0.2"  # the per-record truth, not meta
    assert old["sent temperatures"] == "-"
    assert old["truncated (n/runs)"] == "0/1"
    assert dme._sent_temperatures([{"sent_temperatures": [None, None]}]) == "none"
    assert old["first reply malformed (n/runs)"] == "-"
    assert old["malformed replies (n/all)"] == "-"
    assert old["cold (n/runs)"] == "-"
    assert old["kept median"] == "3.0"


# ---------------------------------------------------------------------------
# LUM-975: the structured-output ship-check harness (pure parts, no model)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ste():
    import sys

    saved = list(sys.path)
    sys.path.insert(0, str(EVAL_DIR))
    try:
        return _load("structured_tasks_eval")
    finally:
        sys.path[:] = saved


def test_task_fixtures_load_with_two_inputs_and_an_expected_answer_per_task(ste):
    fx = ste.load_fixtures()
    for task in ste.TASKS:
        assert len(fx[task]) == 2, task
        assert len({f["id"] for f in fx[task]}) == 2
    assert all("expected_names" in f or f.get("kind") == "smoke_document" for f in fx["entity"])
    assert all(f["expected_pairs"] for f in fx["relation"])
    assert all(len(f["messages"]) >= 4 for f in fx["session"])
    assert all(
        re.fullmatch(r"\d{4}-\d{2}-\d{2}", f["expected_date"]) for f in fx["temporal_extract"]
    )
    for f in fx["judge"]:
        assert set(f["expected"]) == {c["edge_uid"] for c in f["candidates"]}
        assert sorted(f["expected"].values()) == ["not_supersedes", "supersedes"]


def test_every_lever_names_a_real_constant(ste):
    import importlib

    for task, (module_name, constrain, temperature) in ste.LEVERS.items():
        module = importlib.import_module(module_name)
        assert hasattr(module, constrain), (task, constrain)
        if temperature:
            assert hasattr(module, temperature), (task, temperature)
    assert set(ste.LEVERS) == set(ste.TASKS) == set(ste.HELPER_TASK)


def test_quality_scorers_on_canned_good_and_bad_replies(ste):
    assert ste.score_entity_names(["Maren Voss", "Port Elowen"], ["Maren Voss", "Gull Rock"]) == 1
    assert ste.score_entity_names(["Port"], ["Port Elowen"]) == 0  # no partial-word credit
    assert ste.score_relations([("Ada", "Acme")], [["ada", "acme"], ["x", "y"]]) == 1
    assert ste.score_signal({"content_summary": "s", "importance_score": 0.4}) == 2
    assert ste.score_signal({"content_summary": " ", "importance_score": None}) == 0
    assert ste.score_signal({"content_summary": "s", "importance_score": True}) == 1
    assert ste.score_session("They paid.", ["fees"]) == 2
    assert ste.score_session('{"summary": "x"}', []) == 0
    assert ste.score_session("```json", ["a"]) == 1
    from datetime import datetime
    from datetime import timezone

    assert ste.score_date(datetime(2026, 3, 3, tzinfo=timezone.utc), "2026-03-03") == 1
    assert ste.score_date(None, "2026-03-03") == 0

    class V:
        def __init__(self, uid, verdict):
            self.edge_uid, self.verdict = uid, verdict

    expected = {"uid1": "supersedes", "uid2": "not_supersedes"}
    assert ste.score_judge([V("uid1", "supersedes"), V("uid2", "compatible")], expected) == 2
    assert ste.score_judge([V("uid1", "supersedes"), V("uid2", "supersedes")], expected) == 1
    assert ste.score_judge(None, expected) == 0


def test_capturing_schema_off_drops_the_keyword_and_on_keeps_it(ste):
    sent = []

    class Inner:
        def chat(self, *a, **k):
            sent.append(k)
            return SimpleNamespace(text="{}", stop_reason="stop")

    ste.TaskCapture(Inner(), schema="off").chat(messages=[], response_schema={"a": 1})
    ste.TaskCapture(Inner(), schema="on").chat(messages=[], response_schema={"a": 1})
    assert "response_schema" not in sent[0] and sent[1]["response_schema"] == {"a": 1}


def test_schema_and_task_temperature_arguments(ste):
    assert ste.parse_schema_arg("on") is True and ste.parse_schema_arg("OFF") is False
    with pytest.raises(ValueError):
        ste.parse_schema_arg("maybe")
    assert ste.parse_task_temperature_arg("none") is None
    assert ste.parse_task_temperature_arg("0.2") == 0.2
    with pytest.raises(ValueError):
        ste.parse_task_temperature_arg("3")


def test_task_summary_rows_count_failures_quality_and_p95(ste):
    recs = [
        {"label": "a", "task": "entity", "failed": f, "quality": q, "seconds": s, "attempts": 1}
        for f, q, s in [(False, 3, 1.0), (True, 0, 9.0), (False, 4, 2.0)]
    ]
    row = ste.summarize_tasks(recs)[-1]
    assert "| a | entity | 3 | 1 | 7 | 3 | 2.0 | 9.0 | 1 | 0/3 |" == row


def test_levers_context_sets_and_restores_a_task_constant(ste):
    import services.entities as entities

    before = entities._EXTRACT_CONSTRAIN
    with ste._Levers("entity", True, None):
        assert entities._EXTRACT_CONSTRAIN is True
    assert entities._EXTRACT_CONSTRAIN is before
