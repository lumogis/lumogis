# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-975 — the live ship check of the structured-output helper (library of ``default_model_eval``).

An opt-in measurement, not a test. For each background JSON task it runs the **production
function** (``extract_entities``, ``extract_relations``, ``signal_processor._call_llm`` for a news
item and for an email, ``summarize_session``, ``extract_valid_at``, ``judge_contradictions``)
against a synthetic fixture (``fixtures/lum975_tasks.json``) on a live local model, and records,
per run, whether it failed (``[]`` / ``{}`` / ``""`` / ``extract_failed`` / ``None``) and a
quality figure.

``default_model_eval.py --modes tasks`` drives it. The arms the plan compares:

* ``baseline`` — today's code (run from a worktree at the base commit plus this harness);
* ``helper-off`` — the new code, every flag at its default (must match ``baseline``);
* ``schema-on`` — ``--schema on``: each task's grammar and envelope prompt switched on;
* ``temp-0.2`` — ``--task-temperature 0.2`` on top of the chosen arm, for three tasks;
* ``--modes reask`` — replays the saved failed replies once as a resample, once as a reask.

Every record stores ``git rev-parse HEAD``; every raw reply of a failed run is saved beside the
records (synthetic content only, never committed). All text sent to the model is synthetic.
"""

from __future__ import annotations

import inspect
import json
import re
import subprocess
import time
from datetime import datetime
from datetime import timezone
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "lum975_tasks.json"

TASKS = (
    "entity",
    "relation",
    "signal",
    "email",
    "session",
    "temporal_extract",
    "judge",
)

# task -> (module, constrain constant, temperature constant or None)
LEVERS: dict[str, tuple[str, str, str | None]] = {
    "entity": ("services.entities", "_EXTRACT_CONSTRAIN", None),
    "relation": ("services.mcp_write", "_RELATIONS_CONSTRAIN", None),
    "signal": ("services.signal_processor", "_SIGNAL_CONSTRAIN", None),
    "email": ("services.signal_processor", "_EMAIL_CONSTRAIN", "_EMAIL_TEMPERATURE"),
    "session": ("services.memory", "_SUMMARY_CONSTRAIN", "_SUMMARY_TEMPERATURE"),
    "temporal_extract": (
        "plugins.graph.temporal_pipeline",
        "_VALID_AT_CONSTRAIN",
        "_VALID_AT_TEMPERATURE",
    ),
    "judge": ("plugins.graph.temporal_pipeline", "_JUDGE_CONSTRAIN", None),
}

# task -> the registered helper task name (for the reask replay)
HELPER_TASK = {
    "entity": "entity_extraction",
    "relation": "relation_extraction",
    "signal": "signal_enrichment",
    "email": "email_classify",
    "session": "session_summary",
    "temporal_extract": "temporal_extract",
    "judge": "temporal_judge",
}


def load_fixtures(path: Path = FIXTURES) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_schema_arg(value: str) -> bool:
    v = value.strip().lower()
    if v not in ("on", "off"):
        raise ValueError(f"--schema {value!r}: use on or off")
    return v == "on"


def parse_task_temperature_arg(value: str) -> float | None:
    v = value.strip().lower()
    if v == "none":
        return None
    try:
        t = float(v)
    except ValueError:
        t = None
    if t is None or not 0 <= t <= 2:
        raise ValueError(f"--task-temperature {value!r}: use none or a number from 0 to 2")
    return t


def git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            cwd=Path(__file__).resolve().parent,
        )
        return out.stdout.strip() or "unknown"
    except OSError:
        return "unknown"


# -- scorers (pure) -------------------------------------------------------------------------------


def _norm(name: str) -> str:
    return " ".join(str(name).lower().split())


def _tokens(name: str) -> set[str]:
    return set(re.findall(r"[a-z]+", _norm(name)))


def score_entity_names(names: list[str], expected: list[str]) -> int:
    """How many expected names were found (a name matches when every one of its tokens is in one
    extracted name, so ``Port Elowen`` is not found by a bare ``Port``)."""
    have = [_tokens(n) for n in names]
    return sum(1 for e in expected if any(_tokens(e) <= h for h in have))


def score_relations(pairs: list[tuple[str, str]], expected: list[list[str]]) -> int:
    have = {(_norm(a), _norm(b)) for a, b in pairs}
    return sum(1 for a, b in expected if (_norm(a), _norm(b)) in have)


def score_signal(data: dict) -> int:
    summary = data.get("content_summary")
    score = data.get("importance_score")
    return int(isinstance(summary, str) and bool(summary.strip())) + int(
        isinstance(score, (int, float)) and not isinstance(score, bool)
    )


def score_session(summary: str, topics: list) -> int:
    text = (summary or "").strip()
    ok = bool(text) and not text.startswith("{") and not text.startswith("```")
    return int(ok) + int(bool(topics))


def score_date(value: datetime | None, expected: str) -> int:
    return int(value is not None and value.date().isoformat() == expected)


def score_judge(verdicts: list | None, expected: dict[str, str]) -> int:
    if not verdicts:
        return 0
    got = {v.edge_uid: v.verdict for v in verdicts}
    hit = 0
    for uid, want in expected.items():
        have = got.get(uid)
        if have is None:
            continue
        if (want == "supersedes") == (have == "supersedes"):
            hit += 1
    return hit


# -- capture --------------------------------------------------------------------------------------


class TaskCapture:
    """Wraps the arm's provider: keeps each request and reply, counts calls.

    ``schema`` ``"off"`` drops any ``response_schema`` a call site sends (a no-op while every
    flag is at its default); ``"on"`` passes it through. Before Pass 1 the keyword does not
    exist, so the wrapper never adds one.
    """

    def __init__(self, inner, schema: str = "on"):
        self._inner = inner
        self._schema = schema
        self.requests: list[dict] = []
        self.replies: list[tuple[str, str]] = []
        self.error: str | None = None

    def chat(self, *a, **k):
        if self._schema == "off":
            k.pop("response_schema", None)
        self.requests.append(
            {
                "messages": k.get("messages"),
                "system": k.get("system"),
                "max_tokens": k.get("max_tokens"),
                "temperature": k.get("temperature"),
                "response_schema": k.get("response_schema"),
            }
        )
        try:
            resp = self._inner.chat(*a, **k)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {str(exc)[:200]}"
            raise
        self.replies.append((resp.text or "", resp.stop_reason))
        return resp


def _install(capture) -> None:
    import services.privacy_mode as privacy_mod
    import services.task_models as task_models_mod

    import config

    config._get_setting = lambda key, default=None: default
    config.get_llm_provider = lambda *a, **k: capture
    task_models_mod.resolve_task_model = lambda *a, **k: "gemma-standard"
    privacy_mod.resolve_job_model = lambda model, user_id: model


class _Levers:
    """Set one task's code constants for the arm, restore them afterwards."""

    def __init__(self, task: str, schema_on: bool, task_temperature: float | None):
        self.task, self.schema_on, self.task_temperature = task, schema_on, task_temperature
        self._saved: list[tuple[object, str, object]] = []

    def __enter__(self):
        import importlib

        module_name, constrain, temperature = LEVERS[self.task]
        module = importlib.import_module(module_name)
        if self.schema_on and hasattr(module, constrain):
            self._saved.append((module, constrain, getattr(module, constrain)))
            setattr(module, constrain, True)
        if self.task_temperature is not None and temperature and hasattr(module, temperature):
            self._saved.append((module, temperature, getattr(module, temperature)))
            setattr(module, temperature, self.task_temperature)
        return self

    def __exit__(self, *exc):
        for module, name, value in reversed(self._saved):
            setattr(module, name, value)


# -- runners: one production call per task ---------------------------------------------------------


def _run_entity(fx: dict, doc_text: str) -> tuple[bool, int]:
    import services.entities as entities_mod

    text = doc_text if fx.get("kind") == "smoke_document" else fx["text"]
    ents = entities_mod.extract_entities(text, user_id="eval-user")
    names = [e.name for e in ents]
    if fx.get("kind") == "smoke_document":
        from default_model_eval import EXPECTED_ENTITIES

        return not ents, score_entity_names(names, list(EXPECTED_ENTITIES))
    return not ents, score_entity_names(names, fx["expected_names"])


def _run_relation(fx: dict, doc_text: str) -> tuple[bool, int]:
    import services.mcp_write as mcp_write
    from models.entities import ExtractedEntity

    entities = [ExtractedEntity(name=n, entity_type="CONCEPT") for n in fx["entities"]]
    rels = mcp_write.extract_relations(fx["text"], entities, user_id="eval-user")
    return not rels, score_relations([(r.src_name, r.dst_name) for r in rels], fx["expected_pairs"])


def _run_signal(fx: dict, doc_text: str) -> tuple[bool, int]:
    import services.signal_processor as sp

    data = sp._call_llm(
        fx["title"], fx["content"], user_id="eval-user", model_override="gemma-standard"
    )
    return not data, score_signal(data)


def _run_email(fx: dict, doc_text: str) -> tuple[bool, int]:
    import services.signal_processor as sp

    extra = {}
    # The same harness file runs on both commits: the keyword exists only after LUM-975.
    if "task" in inspect.signature(sp._call_llm).parameters:
        extra["task"] = "email_classify"
    data = sp._call_llm(
        fx["title"], fx["content"], user_id="eval-user", model_override="gemma-standard", **extra
    )
    return not data, score_signal(data)


def _run_session(fx: dict, doc_text: str) -> tuple[bool, int]:
    import services.memory as memory

    summary = memory.summarize_session(fx["messages"], session_id="eval", user_id="eval-user")
    return not (summary.summary or "").strip(), score_session(summary.summary, summary.topics)


def _run_temporal_extract(fx: dict, doc_text: str) -> tuple[bool, int]:
    import plugins.graph.temporal_pipeline as tp

    ref = datetime.fromisoformat(fx["reference_time"].replace("Z", "+00:00")).astimezone(timezone.utc)
    when, status = tp.extract_valid_at(fx["text"], ref, "eval-user")
    return status != "ok", score_date(when if status == "ok" else None, fx["expected_date"])


def _run_judge(fx: dict, doc_text: str) -> tuple[bool, int]:
    import plugins.graph.temporal_pipeline as tp

    ref = datetime.fromisoformat(fx["reference_time"].replace("Z", "+00:00")).astimezone(timezone.utc)
    verdicts = tp.judge_contradictions(
        fx["episode"], fx["candidates"], "eval-user", ref, model="gemma-standard"
    )
    return verdicts is None, score_judge(verdicts, fx["expected"])


# The harness seam: one small function per task (the email runner detects the new keyword).
_TASK_RUNNERS = {
    "entity": _run_entity,
    "relation": _run_relation,
    "signal": _run_signal,
    "email": _run_email,
    "session": _run_session,
    "temporal_extract": _run_temporal_extract,
    "judge": _run_judge,
}


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def run_task(args, task: str, fixture: dict, doc_text: str, run: int) -> dict:
    """One production call for ``task`` on ``fixture``; the record the summary reads."""
    from adapters.openai_llm import OpenAILLM

    capture = TaskCapture(
        OpenAILLM(
            model=args.model,
            base_url=args.base_url,
            api_key="x",
            context_budget=8192,
            is_ollama=True,
        ),
        schema="on" if args.schema_on else "off",
    )
    _install(capture)
    t0 = time.time()
    with _Levers(task, args.schema_on, args.task_temperature):
        failed, quality = _TASK_RUNNERS[task](fixture, doc_text)
    secs = time.time() - t0
    texts = [t for t, _ in capture.replies]
    rec = {
        "task": task,
        "fixture": fixture["id"],
        "commit": git_commit(),
        "failed": bool(failed),
        "quality": quality,
        "seconds": round(secs, 1),
        "completion_tokens": sum(estimate_tokens(t) for t in texts),
        "attempts": len(capture.replies),
        "stop_reasons": [s for _, s in capture.replies],
        "schema_sent": any(r.get("response_schema") for r in capture.requests),
        "temperature_sent": [r.get("temperature") for r in capture.requests],
    }
    if capture.error:
        rec["error"] = capture.error
    if failed:
        # Synthetic replies only: saved so the reask replay can try them again.
        rec["_saved"] = {
            "task": task,
            "fixture": fixture["id"],
            "run": run,
            "request": capture.requests[0] if capture.requests else None,
            "reply": texts[-1] if texts else "",
        }
    return rec


def save_failed(out_dir: Path, label: str, rec: dict) -> None:
    saved = rec.pop("_saved", None)
    if not saved:
        return
    d = out_dir / "failed"
    d.mkdir(parents=True, exist_ok=True)
    name = f"{label}-{saved['task']}-{saved['fixture']}-{saved['run']}.json"
    (d / name).write_text(json.dumps(saved), encoding="utf-8")


# -- reask replay -----------------------------------------------------------------------------------


def replay_failures(args, out_dir: Path) -> list[dict]:
    """Send each saved failed request again, as a resample and as a reask; record who fixed it."""
    from adapters.openai_llm import OpenAILLM
    from models.structured_tasks import TASK_SCHEMAS

    import plugins.graph.temporal_pipeline  # noqa: F401  (registers the temporal schemas)
    from services import structured_output as so
    from services.llm_json import salvage_json_array_items

    llm = OpenAILLM(
        model=args.model, base_url=args.base_url, api_key="x", context_budget=8192, is_ollama=True
    )
    results: list[dict] = []
    for path in sorted((out_dir / "failed").glob("*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))
        task = saved["task"]
        if args.tasks and task not in args.tasks:
            continue
        helper_task = HELPER_TASK[task]
        schema = TASK_SCHEMAS[helper_task]
        salvage = salvage_json_array_items if task == "entity" else None
        req = saved["request"] or {}
        base_messages = req.get("messages") or []
        problems = so._parse(saved["reply"], schema, salvage).problems
        arms = {
            "resample": base_messages,
            "reask": so._reask_messages(base_messages, saved["reply"], problems),
        }
        for arm, messages in arms.items():
            kwargs = {"messages": messages, "system": req.get("system"), "max_tokens": req.get("max_tokens") or 512}
            if req.get("temperature") is not None:
                kwargs["temperature"] = req["temperature"]
            if req.get("response_schema") and args.schema_on:
                kwargs["response_schema"] = req["response_schema"]
            t0 = time.time()
            try:
                resp = llm.chat(**kwargs)
                ok = so.parse_structured(
                    resp.text, schema, task=helper_task, model="eval", salvage=salvage, record=False
                ).ok
                err = None
            except Exception as exc:  # noqa: BLE001
                ok, err = False, f"{type(exc).__name__}"
            results.append(
                {
                    "file": path.name,
                    "task": task,
                    "arm": arm,
                    "fixed": bool(ok),
                    "seconds": round(time.time() - t0, 1),
                    **({"error": err} if err else {}),
                }
            )
    return results


# -- grammar size check (step 6b) ---------------------------------------------------------------------


def run_grammar(args) -> list[dict]:
    """One constrained and one unconstrained call per task schema, on a two-line prompt.

    The constrained call carries a worst-case patch (64 enum values) so the grammar size is
    the largest a call site can send. Records seconds for both and whether a 300-char name or
    an off-enum category could be emitted.
    """
    from adapters.openai_llm import OpenAILLM
    from models.structured_tasks import TASK_SCHEMAS

    import plugins.graph.temporal_pipeline  # noqa: F401
    from services import structured_output as so

    llm = OpenAILLM(
        model=args.model, base_url=args.base_url, api_key="x", context_budget=8192, is_ollama=True
    )
    prompt = [{"role": "user", "content": "Reply with an example answer as JSON. Anna Berg met Tomas."}]
    out: list[dict] = []
    for name, cls in sorted(TASK_SCHEMAS.items()):
        schema = so.schema_for(cls)
        rec = {"task": name, "grammar_chars": len(json.dumps(schema))}
        for arm, extra in (("unconstrained", {}), ("constrained", {"response_schema": schema})):
            t0 = time.time()
            try:
                resp = llm.chat(messages=prompt, system=None, max_tokens=400, **extra)
                rec[f"{arm}_seconds"] = round(time.time() - t0, 1)
                rec[f"{arm}_chars"] = len(resp.text or "")
            except Exception as exc:  # noqa: BLE001
                rec[f"{arm}_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        out.append(rec)
    return out


# -- summary (pure) ------------------------------------------------------------------------------------


def _median(values: list[float]) -> float | None:
    vs = sorted(values)
    if not vs:
        return None
    mid = len(vs) // 2
    return vs[mid] if len(vs) % 2 else round((vs[mid - 1] + vs[mid]) / 2, 2)


def _p95(values: list[float]) -> float | None:
    vs = sorted(values)
    if not vs:
        return None
    return vs[min(len(vs) - 1, int(round(0.95 * (len(vs) - 1))))]


def summarize_tasks(recs: list[dict]) -> list[str]:
    """Markdown rows: per label and task, failures, quality and seconds (median and p95)."""
    by: dict[tuple[str, str], list[dict]] = {}
    for r in recs:
        by.setdefault((r["label"], r["task"]), []).append(r)
    lines = [
        "| label | task | runs | failed | quality total | quality median | seconds median "
        "| seconds p95 | attempts median | schema sent |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for (label, task), rs in sorted(by.items()):
        secs = [r["seconds"] for r in rs]
        lines.append(
            f"| {label} | {task} | {len(rs)} | {sum(r['failed'] for r in rs)} "
            f"| {sum(r['quality'] for r in rs)} | {_median([r['quality'] for r in rs])} "
            f"| {_median(secs)} | {_p95(secs)} | {_median([r['attempts'] for r in rs])} "
            f"| {sum(bool(r.get('schema_sent')) for r in rs)}/{len(rs)} |"
        )
    return lines
