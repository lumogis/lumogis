# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1008 — measure one local Ollama model as Lumogis's default chat model.

An opt-in evaluation, not a test: pytest never collects it and CI does not run it. One run
measures one model (one *arm*) in up to three modes:

* ``memory``  — Ollama's memory for the model loaded at a 4096 and an 8192 context
  (``/api/ps``), and the difference between them (ADR 283's "+~448 MiB" is that delta).
  A model Ollama refuses to load for memory is a result (the refusal's GiB figure), exit 4.
* ``extract`` — entity extraction on the release smoke document, through the production
  ``services.entities.extract_entities`` and ``services.entity_quality`` (in-process, the
  model handed over by monkeypatching the provider lookup), scored against the seven
  entities the document names.
* ``prefill`` — time to first token on a prompt of about 7000 tokens, streamed, with the
  real prompt size taken from Ollama's usage (``size_ok`` says whether it is a ~7k run).

The four household questions are *not* measured here: run ``chat_injection_eval.py`` for
the same arm (``--rows main --only H1,H2,H3,H4 --max-tokens 4096``).

Run from ``orchestrator/`` with its venv::

    .venv/bin/python ../scripts/eval/default_model_eval.py \\
        --base-url http://127.0.0.1:11500/v1 --model gemma4:12b-it-qat --label gemma \\
        --container <ollama container name> --max-seconds 1800

LUM-1063 (extraction temperature): ``--modes extract --temperature none|prod|<0-2>``, one label
per arm; ``none`` is the pre-LUM-1063 request, ``prod`` what ``extract_entities`` sends today::

    .venv/bin/python ../scripts/eval/default_model_eval.py --modes extract --extract-runs 16 \\
        --model gemma4:12b-it-qat --label t-0.2 --temperature prod --out ~/.cache/lum-1063-eval/

LUM-975 (structured output): ``--modes tasks`` runs the seven background JSON tasks (entity,
relation, signal, email, session, temporal_extract, judge) through their production functions
on ``fixtures/lum975_tasks.json``, ``--task-runs`` per fixture; ``--schema on`` switches each
task's grammar on, ``--task-temperature 0.2`` its new temperature; ``--modes reask`` replays the
saved failed replies as a resample and as a reask; ``--modes grammar`` times one constrained and
one unconstrained call per schema. The arms and the ship rule are in ``structured_tasks_eval.py``::

    .venv/bin/python ../scripts/eval/default_model_eval.py --modes tasks \\
        --model gemma4:12b-it-qat --label baseline --out ~/.cache/lum-975-eval/ --max-seconds 3000

Re-running the same command resumes: finished ``(label, mode, run)`` cells are skipped;
``--max-seconds`` stops cleanly (exit 3) so a long run can go in slices. Exit codes: 0 done,
2 setup error, 3 slice used up, 4 refused for memory.

All text sent to the model is synthetic (the smoke document and ``chat_injection_eval``'s
constants); no personal data.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from chat_injection_eval import EVERYDAY_TURNS  # noqa: E402
from chat_injection_eval import _setup_imports  # noqa: E402
from chat_injection_eval import strip_think  # noqa: E402
import structured_tasks_eval as ste  # noqa: E402

SMOKE_DOC = (
    Path(__file__).resolve().parents[1] / "release" / "smoke" / "fixtures" / "smoke-document.txt"
)
PREFILL_QUESTION = "Remind me: how long should I boil an egg so the yolk is still soft?"
PREFILL_SYSTEM = (
    "You are Lumogis, a friendly assistant for a household. Answer briefly and plainly."
)
CONTEXTS = (4096, 8192)

# canonical name -> the tokens that identify it (a bare "Port" or "Street" is not a match)
EXPECTED_ENTITIES: dict[str, frozenset[str]] = {
    "Port Elowen": frozenset({"elowen"}),
    "Maren Voss": frozenset({"maren", "voss"}),
    "Tobias Hale": frozenset({"tobias", "hale"}),
    "Quay Street": frozenset({"quay"}),
    "Gull Rock": frozenset({"gull"}),
    "Priya Anand": frozenset({"priya", "anand"}),
    "Jonas Berg": frozenset({"jonas", "berg"}),
}

_UNITS = {
    "b": 1,
    "kb": 1000,
    "kib": 1024,
    "mb": 1000**2,
    "mib": 1024**2,
    "gb": 1000**3,
    "gib": 1024**3,
    "tb": 1000**4,
    "tib": 1024**4,
}

# Ollama timeout the streamed first token / the non-streamed total is compared against.
# Set from adapters.openai_llm once Core is importable (see main()).
OLLAMA_TIMEOUT_S = 300.0

# --------------------------------------------------------------------------- pure helpers


def ollama_root(base_url: str) -> str:
    """``http://host:11434/v1/`` -> ``http://host:11434``."""
    url = base_url.rstrip("/")
    if url.endswith("/v1"):
        url = url[: -len("/v1")]
    return url.rstrip("/")


_REFUSAL = re.compile(r"requires more system memory \((\d+(?:\.\d+)?) GiB\)")


def parse_refusal_gib(text: str) -> float | None:
    """The GiB figure of Ollama's "model requires more system memory (X GiB) ..." refusal."""
    m = _REFUSAL.search(text or "")
    return float(m.group(1)) if m else None


def _ps_entry(ps_json: dict, model: str) -> dict | None:
    """The ``/api/ps`` entry whose ``name`` or ``model`` is ``model`` (``:latest`` if untagged)."""
    wanted = {model}
    if ":" not in model:
        wanted.add(model + ":latest")
    for entry in (ps_json or {}).get("models") or []:
        if entry.get("name") in wanted or entry.get("model") in wanted:
            return entry
    return None


def parse_ps_size(ps_json: dict, model: str) -> tuple[int, int] | None:
    """``(size, size_vram)`` in bytes of ``model`` in an ``/api/ps`` reply, or ``None``."""
    entry = _ps_entry(ps_json, model)
    if entry is None:
        return None
    return int(entry.get("size") or 0), int(entry.get("size_vram") or 0)


_MEM = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)\s*/")


def parse_docker_mem(text: str) -> int | None:
    """Bytes from the used half of ``docker stats``' ``MemUsage`` (``1.5GiB / 7.6GiB``)."""
    m = _MEM.match(text or "")
    if not m:
        return None
    unit = _UNITS.get(m.group(2).lower())
    if unit is None:
        return None
    return int(round(float(m.group(1)) * unit))


def build_prefill_messages(target_tokens: int, nonce: str, estimate) -> tuple[str, list[dict]]:
    """(system, messages) of at least ``target_tokens`` estimated tokens.

    The nonce is the system prompt's first line, so Ollama's prompt cache never reuses a
    previous run's prefix. The history cycles ``EVERYDAY_TURNS``; the last message is the
    fixed question.
    """
    system = f"Session {nonce}\n{PREFILL_SYSTEM}"
    messages: list[dict] = []
    total = estimate(system) + estimate(PREFILL_QUESTION)
    i = 0
    while total < target_tokens:
        q, a = EVERYDAY_TURNS[i % len(EVERYDAY_TURNS)]
        messages.append({"role": "user", "content": q})
        messages.append({"role": "assistant", "content": a})
        total += estimate(q) + estimate(a)
        i += 1
    messages.append({"role": "user", "content": PREFILL_QUESTION})
    return system, messages


def _norm(name: str) -> str:
    return " ".join(name.lower().split())


def score_extraction(names: list[str], doc_text: str) -> dict:
    """Score extracted entity names against ``EXPECTED_ENTITIES``.

    ``extra`` is not an error count (the prompt also asks for PROJECT and CONCEPT);
    ``not_in_doc`` is the invention measure.
    """
    seen: list[str] = []
    for n in names:
        k = _norm(n)
        if k and k not in seen:
            seen.append(k)
    doc = _norm(doc_text)
    found: list[str] = []
    extra = not_in_doc = 0
    for k in seen:
        tokens = set(re.findall(r"[a-z]+", k))
        hit = [c for c, distinct in EXPECTED_ENTITIES.items() if tokens & distinct]
        for c in hit:
            if c not in found:
                found.append(c)
        if not hit:
            extra += 1
        if k not in doc:
            not_in_doc += 1
    return {
        "found": len(found),
        "expected": len(EXPECTED_ENTITIES),
        "extra": extra,
        "not_in_doc": not_in_doc,
        "found_names": found,
    }


def prefill_size_ok(
    prompt_tokens: int | None, context: int = 8192, max_tokens: int = 300, floor: int = 6500
) -> bool:
    """True only for a real ``floor <= prompt_tokens <= context - max_tokens`` prompt."""
    if prompt_tokens is None:
        return False
    return floor <= prompt_tokens <= context - max_tokens


# --------------------------------------------------------------------------- Ollama calls


def _http(
    method: str, url: str, body: dict | None = None, timeout: float = 1800
) -> tuple[int, str]:
    """(status, body text). An HTTP error is returned, not raised; a dead server raises."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (local URL)
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _docker_mem(container: str | None, warned: list[bool]) -> int | None:
    if not container:
        return None
    try:
        out = subprocess.run(  # argv list, no shell
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", container],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout.strip()
        value = parse_docker_mem(out)
        if value is None:
            raise ValueError(f"unreadable docker stats output: {out[:60]!r}")
        return value
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        if not warned[0]:
            print(
                f"warning: docker stats failed ({exc}); container_bytes will be null",
                file=sys.stderr,
            )
            warned[0] = True
        return None


def run_memory(args, root: str, warned: list[bool]) -> dict:
    rec: dict = {}
    peak = 0
    for n in CONTEXTS:
        t0 = time.time()
        status, text = _http(
            "POST",
            f"{root}/api/generate",
            {"model": args.model, "prompt": "", "stream": False, "options": {"num_ctx": n}},
        )
        rec[f"load_s_{n}"] = round(time.time() - t0, 1)
        peak = max(peak, _docker_mem(args.container, warned) or 0)
        if status != 200:
            gib = parse_refusal_gib(text)
            if gib is not None:
                rec[f"refused_{n}"] = True
                rec[f"required_gib_{n}"] = gib
            else:
                rec[f"error_{n}"] = f"HTTP {status}: {text[:200]}"
            continue
        ps_status, ps_text = _http("GET", f"{root}/api/ps")
        ps = json.loads(ps_text) if ps_status == 200 else {}
        sizes = parse_ps_size(ps, args.model)
        if sizes is not None:
            rec[f"size_{n}"], rec[f"size_vram_{n}"] = sizes
        entry = _ps_entry(ps, args.model)
        if entry is not None and "context_length" in entry:
            rec[f"context_length_{n}"] = entry["context_length"]
        _http("POST", f"{root}/api/generate", {"model": args.model, "keep_alive": 0})
    if "size_4096" in rec and "size_8192" in rec:
        rec["kv_delta_bytes"] = rec["size_8192"] - rec["size_4096"]
    if peak:
        rec["container_bytes"] = peak
    rec["refused"] = bool(rec.get("refused_8192"))
    return rec


def parse_temperature_arg(value: str) -> str | float:
    """``--temperature``: ``"prod"``, ``"none"``, or a float in [0, 2] (LUM-1063).

    ``prod`` leaves what ``extract_entities`` sends untouched, ``none`` removes it (the
    pre-LUM-1063 request), a number replaces it. 0–2 is the OpenAI-compatible range.
    """
    v = value.strip().lower()
    if v in ("prod", "none"):
        return v
    try:
        t = float(v)
    except ValueError:
        t = None
    if t is None or not 0 <= t <= 2:
        raise ValueError(f"--temperature {value!r}: use prod, none, or a number from 0 to 2")
    return t


def reply_stats(texts: list[str]) -> dict:
    """Malformed-reply counts for one extraction run (LUM-1063).

    "Malformed" is the production predicate: ``parse_json_list`` returns ``None``. A reply
    the salvage could partly rescue still counts: this measures what the model got wrong.
    """
    from services.llm_json import parse_json_list

    bad = [parse_json_list(t) is None for t in texts]
    return {
        "first_reply_malformed": bool(bad and bad[0]),
        "replies": len(texts),
        "malformed_replies": sum(bad),
    }


class _Capturing:
    """Wraps the arm's provider; keeps each reply's text and stop reason, and any error.

    ``temperature`` (LUM-1063): ``"prod"`` passes the caller's value through, ``"none"``
    removes it, a float replaces it. ``sent_temperatures`` holds what each call sent.
    """

    def __init__(self, inner, temperature: str | float = "prod"):
        self._inner = inner
        self._temperature = temperature
        self.replies: list[tuple[str, str]] = []
        self.sent_temperatures: list[float | None] = []
        self.error: str | None = None
        self.longest_call_s = 0.0

    def chat(self, *a, **k):
        if self._temperature == "none":
            k.pop("temperature", None)
        elif self._temperature != "prod":
            k["temperature"] = self._temperature
        self.sent_temperatures.append(k.get("temperature"))
        t0 = time.time()
        try:
            resp = self._inner.chat(*a, **k)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {str(exc)[:200]}"
            raise
        finally:
            self.longest_call_s = max(self.longest_call_s, time.time() - t0)
        self.replies.append((resp.text or "", resp.stop_reason))
        return resp


def run_extract(args, doc_text: str, warned: list[bool], run: int = 0) -> dict:
    import services.entities as entities_mod
    import services.entity_quality as quality_mod
    import services.privacy_mode as privacy_mod
    import services.task_models as task_models_mod
    from adapters.openai_llm import OpenAILLM
    from services.llm_json import parse_json_list

    import config

    capture = _Capturing(
        OpenAILLM(
            model=args.model,
            base_url=args.base_url,
            api_key="x",
            context_budget=8192,
            is_ollama=True,
        ),
        temperature=args.temperature,
    )
    config._get_setting = lambda key, default=None: default
    config.get_llm_provider = lambda *a, **k: capture
    task_models_mod.resolve_task_model = lambda *a, **k: "gemma-standard"
    privacy_mod.resolve_job_model = lambda model, user_id: model

    t0 = time.time()
    entities = entities_mod.extract_entities(doc_text, user_id="eval-user")
    secs = time.time() - t0
    kept, discarded = quality_mod.score_and_filter_entities(entities, "eval-user")

    texts = [t for t, _ in capture.replies]
    stops = [s for _, s in capture.replies]
    think_chars = sum(strip_think(t)[1] for t in texts)
    parsed_last = parse_json_list(texts[-1]) if texts else None
    truncated = "length" in stops
    rec = {
        # the label's run 0: cold only if this process loaded the model for it (a warm-up
        # run under another label makes it warm); as in prefill
        "cold": run == 0,
        "seconds": round(secs, 1),
        "temperature_mode": args.temperature,
        # every call's value, so the prod arm proves the retry sent it too
        "sent_temperatures": capture.sent_temperatures,
        "sent_temperature": (capture.sent_temperatures[0] if capture.sent_temperatures else None),
        **reply_stats(texts),
        "raw_replies": texts,
        "stop_reasons": stops,
        "think_chars": think_chars,
        "raw_items": None if parsed_last is None else len(parsed_last),
        "cleaned": len(entities),
        "kept": len(kept),
        "staged": sum(bool(getattr(e, "is_staged", False)) for e in kept),
        "discarded": discarded,
        "truncated": truncated,
        "parse_failed": (
            not entities
            and not truncated
            and bool(texts)
            and all(parse_json_list(t) is None for t in texts)
        ),
        # the 300 s limit applies to each call, and extract_entities makes up to two
        "longest_call_s": round(capture.longest_call_s, 1),
        "over_timeout": capture.longest_call_s > OLLAMA_TIMEOUT_S,
        "score": score_extraction([e.name for e in kept], doc_text),
        "container_bytes": _docker_mem(args.container, warned),
    }
    if think_chars and texts:
        unthought = parse_json_list(strip_think(texts[-1])[0])
        rec["raw_items_unthought"] = None if unthought is None else len(unthought)
    if capture.error:
        rec["error"] = capture.error
    return rec


def run_prefill(args, run: int, warned: list[bool]) -> dict:
    import openai
    from services.context_budget import estimate_tokens

    nonce = f"run {args.label}-{run}-{uuid.uuid4().hex[:8]}"
    system, messages = build_prefill_messages(args.prefill_tokens, nonce, estimate_tokens)
    client = openai.OpenAI(base_url=args.base_url, api_key="x", timeout=900, max_retries=0)
    rec: dict = {
        "cold": run == 0,
        "estimated_tokens": estimate_tokens(system)
        + sum(estimate_tokens(m["content"]) for m in messages),
    }
    t0 = time.time()
    first = ttft = None
    reasoning_chars = completion = 0
    prompt_tokens = finish = None
    try:
        stream = client.chat.completions.create(
            model=args.model,
            messages=[{"role": "system", "content": system}, *messages],
            max_tokens=300,
            temperature=0,
            stream=True,
            stream_options={"include_usage": True},
        )
        for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                prompt_tokens = getattr(usage, "prompt_tokens", prompt_tokens)
                completion = getattr(usage, "completion_tokens", completion) or completion
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta
            if choice.finish_reason:
                finish = choice.finish_reason
            extra = getattr(delta, "model_extra", None) or {}
            reasoning = (
                getattr(delta, "reasoning", None)
                or extra.get("reasoning")
                or extra.get("reasoning_content")
            )
            if reasoning:
                reasoning_chars += len(reasoning)
                if first is None:
                    first = time.time() - t0
            if delta.content:
                if first is None:
                    first = time.time() - t0
                if ttft is None:
                    ttft = time.time() - t0
    except openai.APITimeoutError:
        rec["timeout"] = True
        rec["over_timeout_stream"] = rec["over_timeout_nonstream"] = True
        rec["seconds"] = round(time.time() - t0, 1)
        return rec
    except openai.APIError as exc:
        rec["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        rec["seconds"] = round(time.time() - t0, 1)
        return rec
    total = time.time() - t0
    rec.update(
        {
            "seconds": round(total, 1),
            "first_token_s": None if first is None else round(first, 1),
            "ttft_s": None if ttft is None else round(ttft, 1),
            "total_s": round(total, 1),
            "reasoning_chars": reasoning_chars,
            "finish_reason": finish,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion,
            "size_ok": prefill_size_ok(prompt_tokens, max_tokens=300),
            "over_timeout_stream": first is not None and first > OLLAMA_TIMEOUT_S,
            "over_timeout_nonstream": total > OLLAMA_TIMEOUT_S,
            "container_bytes": _docker_mem(args.container, warned),
        }
    )
    return rec


# --------------------------------------------------------------------------- summary


def _med(values: list) -> str:
    vals = [v for v in values if v is not None]
    return f"{statistics.median(vals):.1f}" if vals else "-"


def _gib(b) -> str:
    return "-" if b is None else f"{b / 1024**3:.2f}"


def _count(rs: list[dict], key: str) -> str:
    """``n/m`` over the records that carry ``key`` (LUM-1063 fields); ``-`` when none do."""
    have = [r for r in rs if key in r]
    return f"{sum(bool(r[key]) for r in have)}/{len(have)}" if have else "-"


def _sent_temperatures(rs: list[dict]) -> str:
    """Distinct temperatures each call sent, over the label's runs (``-`` before LUM-1063).

    The per-record truth: ``meta`` holds only the current invocation's ``--temperature``.
    """
    have = [r for r in rs if "sent_temperatures" in r]
    if not have:
        return "-"
    vals = {t for r in have for t in r["sent_temperatures"]}
    return ",".join(sorted(("none" if t is None else str(t)) for t in vals)) or "-"


def _malformed_replies(rs: list[dict]) -> str:
    have = [r for r in rs if "malformed_replies" in r and "replies" in r]
    if not have:
        return "-"
    return f"{sum(r['malformed_replies'] for r in have)}/{sum(r['replies'] for r in have)}"


def summarize(out_dir: Path, meta: dict) -> None:
    path = out_dir / "results.jsonl"
    recs = [json.loads(line) for line in path.read_text().splitlines() if line]
    by: dict[tuple[str, str], list[dict]] = {}
    for r in recs:
        by.setdefault((r["mode"], r["label"]), []).append(r)
    lines = ["# default_model_eval summary", "", f"Meta: `{json.dumps(meta)}`", ""]

    lines += [
        "## memory (GiB, Ollama /api/ps)",
        "",
        "| label | model | size 4096 | size 8192 | vram 8192 | KV delta MiB | refused (GiB needed) "
        "| container peak GiB |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for (mode, label), rs in sorted(by.items()):
        if mode != "memory":
            continue
        r = rs[-1]
        kv = r.get("kv_delta_bytes")
        refused = r.get("required_gib_8192") if r.get("refused") else "-"
        lines.append(
            f"| {label} | {r['model']} | {_gib(r.get('size_4096'))} | {_gib(r.get('size_8192'))} "
            f"| {_gib(r.get('size_vram_8192'))} | {'-' if kv is None else f'{kv / 1024**2:.0f}'} "
            f"| {refused} | {_gib(r.get('container_bytes'))} |"
        )

    lines += [
        "",
        "## extract (smoke document, kept names)",
        "",
        "| label | runs | found/7 median (min) | extra median | not_in_doc median "
        "| truncated (n/runs) | parse failed | discarded median | staged median "
        "| seconds median (max) | over timeout | first reply malformed (n/runs) "
        "| malformed replies (n/all) | kept median | cold (n/runs) | sent temperatures |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- "
        "| --- | --- |",
    ]
    for (mode, label), rs in sorted(by.items()):
        if mode != "extract":
            continue
        secs = [r["seconds"] for r in rs]
        lines.append(
            f"| {label} | {len(rs)} | {_med([r['score']['found'] for r in rs])} "
            f"({min(r['score']['found'] for r in rs)}) | {_med([r['score']['extra'] for r in rs])} "
            f"| {_med([r['score']['not_in_doc'] for r in rs])} "
            f"| {sum(r['truncated'] for r in rs)}/{len(rs)} | {sum(r['parse_failed'] for r in rs)} "
            f"| {_med([r['discarded'] for r in rs])} | {_med([r['staged'] for r in rs])} "
            f"| {_med(secs)} ({max(secs):.1f}) | {sum(r['over_timeout'] for r in rs)} "
            f"| {_count(rs, 'first_reply_malformed')} | {_malformed_replies(rs)} "
            f"| {_med([r.get('kept') for r in rs])} | {_count(rs, 'cold')} "
            f"| {_sent_temperatures(rs)} |"
        )

    lines += [
        "",
        "## prefill (streamed, ~7k tokens; medians over warm size_ok runs)",
        "",
        "| label | runs ok/all | prompt tokens | first token s | content TTFT s | total s "
        "| cold first token s | cold total s | over 300 s streamed | over 300 s non-streamed "
        "| reasoning chars max | finish reasons |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for (mode, label), rs in sorted(by.items()):
        if mode != "prefill":
            continue
        ok = [r for r in rs if r.get("size_ok")]
        warm = [r for r in ok if not r.get("cold")]
        cold = next((r for r in ok if r.get("cold")), {})
        timed_out = [r for r in rs if r.get("timeout")]
        lines.append(
            f"| {label} | {len(ok)}/{len(rs)} ({len(timed_out)} timed out) "
            f"| {_med([r.get('prompt_tokens') for r in ok])} "
            f"| {_med([r.get('first_token_s') for r in warm])} "
            f"| {_med([r.get('ttft_s') for r in warm])} | {_med([r.get('total_s') for r in warm])} "
            f"| {cold.get('first_token_s', '-')} | {cold.get('total_s', '-')} "
            f"| {sum(bool(r.get('over_timeout_stream')) for r in ok + timed_out)} "
            f"| {sum(bool(r.get('over_timeout_nonstream')) for r in ok + timed_out)} "
            f"| {max([r.get('reasoning_chars', 0) for r in ok] or [0])} "
            f"| {','.join(sorted({str(r.get('finish_reason')) for r in ok})) or '-'} |"
        )
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


# --------------------------------------------------------------------------- main


def _run_tasks_mode(args, out_dir, results, done, doc_text, out_of_time, base) -> int | None:
    """LUM-975 ``tasks`` mode: each task x fixture x run is one resumable cell."""
    fixtures = ste.load_fixtures()
    for task in args.tasks:
        for fx in fixtures[task]:
            mode = f"task:{task}:{fx['id']}"
            for run in range(args.task_runs):
                key = (args.label, mode, run)
                if key in done:
                    continue
                if out_of_time():
                    print("time slice used up; re-run the same command to continue", flush=True)
                    return 3
                rec = ste.run_task(args, task, fx, doc_text, run)
                if rec.get("error"):
                    # not recorded: a re-run repeats the cell
                    print(f"{args.label} {mode} run={run} error, not recorded: {rec['error']}")
                    continue
                ste.save_failed(out_dir, args.label, rec)
                rec = base(mode, run) | rec
                _write(results, rec)
                done[key] = rec
                print(
                    f"{args.label} {mode} run={run} {rec['seconds']}s failed={rec['failed']} "
                    f"quality={rec['quality']}",
                    flush=True,
                )
    recs = [r for r in done.values() if str(r.get("mode", "")).startswith("task:")]
    if recs:
        print("\n".join(ste.summarize_tasks(recs)), flush=True)
    return None


def _write(path: Path, rec: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def main() -> int:
    global OLLAMA_TIMEOUT_S
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:11500/v1")
    ap.add_argument("--model", required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--modes", default="memory,extract,prefill")
    ap.add_argument("--extract-runs", type=int, default=6)
    ap.add_argument("--prefill-runs", type=int, default=3)
    ap.add_argument("--prefill-tokens", type=int, default=7000)
    ap.add_argument("--container", help="docker container name to sample with docker stats")
    ap.add_argument("--out", default="~/.cache/lum-1008-eval/")
    ap.add_argument(
        "--max-seconds", type=float, default=0, help="stop after this long (resume later)"
    )
    ap.add_argument(
        "--temperature",
        default="prod",
        help=(
            "extract mode only (LUM-1063): prod = what extract_entities sends, none = send "
            "no temperature (pre-LUM-1063), or a number from 0 to 2. Prefill keeps its own "
            "temperature=0"
        ),
    )
    ap.add_argument(
        "--tasks",
        default="",
        help="tasks mode (LUM-975): comma list of " + ",".join(ste.TASKS) + " (default: all)",
    )
    ap.add_argument("--task-runs", type=int, default=8, help="tasks mode: runs per fixture")
    ap.add_argument(
        "--schema",
        default="off",
        help=(
            "tasks mode (LUM-975): on = switch each task's grammar and envelope prompt on, off "
            "= every flag at its shipped default (and drop any schema a call site sends)"
        ),
    )
    ap.add_argument(
        "--task-temperature",
        default="none",
        help="tasks mode (LUM-975): none, or a number forced as the task's new temperature",
    )
    ap.add_argument("--summary-only", action="store_true")
    ap.add_argument("--orchestrator-dir")
    args = ap.parse_args()
    args.label = args.label or args.model
    try:
        args.temperature = parse_temperature_arg(args.temperature)
        args.schema_on = ste.parse_schema_arg(args.schema)
        args.task_temperature = ste.parse_task_temperature_arg(args.task_temperature)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {"model": args.model, "base_url": args.base_url, "temperature": args.temperature}
    results = out_dir / "results.jsonl"
    if args.summary_only:
        summarize(out_dir, meta)
        return 0

    all_modes = ("memory", "extract", "prefill", "tasks", "reask", "grammar")
    modes = [m for m in all_modes if m in args.modes.split(",")]
    args.tasks = [t for t in args.tasks.split(",") if t] or list(ste.TASKS)
    unknown = [t for t in args.tasks if t not in ste.TASKS]
    if unknown:
        print(f"unknown task(s): {unknown}; use {','.join(ste.TASKS)}", file=sys.stderr)
        return 2
    root = ollama_root(args.base_url)
    try:
        status, text = _http("GET", f"{root}/api/tags", timeout=30)
    except (urllib.error.URLError, OSError) as exc:
        print(f"Ollama is not reachable at {root}: {exc}", file=sys.stderr)
        return 2
    have = {m.get("name") for m in json.loads(text).get("models", [])} if status == 200 else set()
    if args.model not in have and f"{args.model}:latest" not in have:
        print(f"model not pulled: run `ollama pull {args.model}`", file=sys.stderr)
        return 2

    if set(modes) & {"extract", "prefill", "tasks", "reask", "grammar"}:
        orch = (
            Path(args.orchestrator_dir)
            if args.orchestrator_dir
            else Path(__file__).resolve().parents[2] / "orchestrator"
        )
        _setup_imports(orch.resolve())
        from adapters.openai_llm import _OLLAMA_TIMEOUT_S

        OLLAMA_TIMEOUT_S = _OLLAMA_TIMEOUT_S

    done: dict[tuple[str, str, int], dict] = {}
    if results.exists():
        for line in results.read_text().splitlines():
            if line:
                r = json.loads(line)
                done[(r["label"], r["mode"], r["run"])] = r

    doc_text = SMOKE_DOC.read_text(encoding="utf-8")
    started = time.time()
    warned = [False]
    errors = 0

    def out_of_time() -> bool:
        return bool(args.max_seconds) and time.time() - started > args.max_seconds

    def base(mode: str, run: int) -> dict:
        return {"label": args.label, "model": args.model, "mode": mode, "run": run}

    if "tasks" in modes:
        code = _run_tasks_mode(args, out_dir, results, done, doc_text, out_of_time, base)
        if code is not None:
            return code
    if "reask" in modes:
        rows = ste.replay_failures(args, out_dir)
        with (out_dir / "reask-results.jsonl").open("a", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps({"label": args.label, **row}) + "\n")
        for task in sorted({r["task"] for r in rows}):
            for arm in ("resample", "reask"):
                sub_rows = [r for r in rows if r["task"] == task and r["arm"] == arm]
                print(
                    f"reask {task} {arm}: fixed {sum(r['fixed'] for r in sub_rows)}"
                    f"/{len(sub_rows)}",
                    flush=True,
                )
    if "grammar" in modes:
        for row in ste.run_grammar(args):
            print(json.dumps(row), flush=True)
            _write(out_dir / "grammar.jsonl", {"label": args.label, **row})

    for mode in [m for m in modes if m in ("memory", "extract", "prefill")]:
        runs = {"memory": 1, "extract": args.extract_runs, "prefill": args.prefill_runs}[mode]
        for run in range(runs):
            key = (args.label, mode, run)
            if key in done:
                if mode == "memory" and done[key].get("refused"):
                    print(f"{args.label}: refused for memory (recorded earlier)", flush=True)
                    return 4
                if mode == "prefill" and done[key].get("timeout"):
                    break
                continue
            if out_of_time():
                print("time slice used up; re-run the same command to continue", flush=True)
                return 3
            if mode == "memory":
                rec = base(mode, run) | run_memory(args, root, warned)
                rec["seconds"] = round(sum(v for k, v in rec.items() if k.startswith("load_s_")), 1)
            elif mode == "extract":
                rec = base(mode, run) | run_extract(args, doc_text, warned, run=run)
            else:
                rec = base(mode, run) | run_prefill(args, run, warned)
            if mode != "memory" and rec.get("error"):
                # not recorded: a re-run repeats the cell (an error row would sit in the medians)
                print(
                    f"{args.label} {mode} run={run} error, not recorded: {rec['error']}", flush=True
                )
                errors += 1
                continue
            bad_first_size = (
                mode == "prefill" and run == 0 and not rec.get("timeout") and not rec.get("size_ok")
            )
            if bad_first_size:
                print(
                    f"prefill prompt was {rec.get('prompt_tokens')} real tokens, not ~7k "
                    "(run not recorded); adjust --prefill-tokens and re-run",
                    flush=True,
                )
                return 2
            _write(results, rec)
            done[key] = rec
            print(
                f"{args.label} {mode} run={run} {rec.get('seconds')}s "
                + json.dumps({k: v for k, v in rec.items() if k in _BRIEF}),
                flush=True,
            )
            if mode == "memory" and rec.get("refused"):
                print(
                    f"{args.label}: Ollama needs {rec.get('required_gib_8192')} GiB; "
                    "other modes skipped for this arm",
                    flush=True,
                )
                return 4
            if mode == "prefill" and rec.get("timeout"):
                print("prefill passed 900 s; remaining prefill runs skipped", flush=True)
                break
    if results.exists():
        summarize(out_dir, meta)
    if errors:
        print(f"{errors} cell(s) failed and were not recorded; re-run to repeat them", flush=True)
        return 2
    print("all calls done", flush=True)
    return 0


_BRIEF = {
    "size_8192",
    "kv_delta_bytes",
    "refused",
    "score",
    "truncated",
    "parse_failed",
    "first_token_s",
    "ttft_s",
    "prompt_tokens",
    "size_ok",
    "timeout",
    "error",
}

if __name__ == "__main__":
    raise SystemExit(main())
