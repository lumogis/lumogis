# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Routine scheduling and execution service.

register_routine(spec): upserts the routines row (keeping a member's approval, LUM-1028) and
schedules from the stored approval.
run_routine(name): executes the routine, writes audit trail, saves output to the outbox
(weekly_review: one folder per member, outbox/<user_id>/).
register_all(): called from main.py — registers two built-in routines on startup.

Built-in routines:
  weekly_review — Sunday 18:00, collects week's signals/sessions/entities into JSON.
    Requires approval. Optionally appends LLM prose summary.
    Context budget: top 10 signals (relevance DESC), top 10 entities (mention_count DESC),
    5 session summaries the member may see (Postgres `sessions`, visible_filter,
    updated_at DESC). Truncated if it still exceeds llama budget - 600.
  inbox_digest — daily at DIGEST_TIME - 30min, lists new inbox files with metadata.
    Auto-approved.
"""

import dataclasses
import json
import logging
import os
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Optional

from models.actions import RoutineSpec

import config
from services import task_models

_log = logging.getLogger(__name__)

_WORKSPACE = Path(os.environ.get("WORKSPACE_PATH", "/workspace"))
_OUTBOX = _WORKSPACE / "outbox"
_REVIEW = _WORKSPACE / "review"

# In-memory registry of running APScheduler job IDs.
_routine_jobs: dict[tuple[str, str], str] = {}  # (routine_name, user_id) -> job_id

# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def register_all() -> None:
    """Register built-in routines on startup. Called from main.py lifespan.

    Rows and jobs are created only here, at start: a member added or re-enabled
    later gets them at the next start (LUM-1028 note; owner: LUM-360).
    """
    _ensure_weekly_review()
    _ensure_inbox_digest()
    _log.info("Built-in routines registered")


# Ownership of a routine row (LUM-1028):
#   * Code-owned, refreshed at every start: description, schedule_cron, steps,
#     requires_approval and enabled.
#   * Member-owned: approved_at. A stored approval is kept (COALESCE) unless the
#     routine has newly become approval-required (old row requires_approval =
#     false, new spec true). Then the spec's value is written, so the member must
#     opt in again.
#
# What an approval covers: the routine's name and stated purpose, not its code.
# If a release widens what an approval-required built-in reads or sends, give it
# a new name, which starts every member at "not approved".
#
# Contract for callers: a spec with requires_approval=True must carry
# approved_at=None. Approval is given only by approve_routine. A non-NULL value
# would re-approve a revoked row at the next registration.
#
# Auto-approved routines: for requires_approval=False, approved_at is only a
# display flag. _maybe_schedule and run_routine ignore it, so revoking one lasts
# only until the next start. A real "pause" needs its own state.
#
# enabled has the same overwrite shape (EXCLUDED.enabled). That is harmless while
# nothing writes false, but whoever adds a writer must make it member-owned like
# approved_at.
_REGISTER_ROUTINE_SQL = (
    "INSERT INTO routines "
    "(id, user_id, name, description, schedule_cron, steps, requires_approval, "
    "approved_at, enabled) "
    "VALUES (gen_random_uuid(), %s, %s, %s, %s, %s::jsonb, %s, %s, %s) "
    "ON CONFLICT (name, user_id) DO UPDATE SET "
    "description = EXCLUDED.description, "
    "schedule_cron = EXCLUDED.schedule_cron, "
    "steps = EXCLUDED.steps, "
    "requires_approval = EXCLUDED.requires_approval, "
    "approved_at = CASE "
    "WHEN EXCLUDED.requires_approval AND NOT routines.requires_approval "
    "THEN EXCLUDED.approved_at "
    "ELSE COALESCE(routines.approved_at, EXCLUDED.approved_at) "
    "END, "
    "enabled = EXCLUDED.enabled "
    "RETURNING approved_at"
)


def register_routine(spec: RoutineSpec) -> None:
    """Upsert a RoutineSpec and schedule it from the approval the row holds.

    The spec's code-owned fields are refreshed; a stored approval is kept
    (see _REGISTER_ROUTINE_SQL). Scheduling reads the returned approved_at,
    not the spec's, so an approved routine is scheduled again after a restart.
    If the store returns no row (only fakes do), an approval-required
    spec is treated as not approved (fails closed).
    """
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        _REGISTER_ROUTINE_SQL,
        (
            spec.user_id,
            spec.name,
            spec.description,
            spec.schedule_cron,
            json.dumps(spec.steps),
            spec.requires_approval,
            spec.approved_at,
            spec.enabled,
        ),
    )
    if row:
        approved_at = row["approved_at"]
    else:
        approved_at = None if spec.requires_approval else spec.approved_at
    _maybe_schedule(dataclasses.replace(spec, approved_at=approved_at))


def run_routine(name: str, *, user_id: str) -> dict:
    """Execute a routine by name. Returns {success, output, error}.

    Phase 3: ``user_id`` is keyword-only and required.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("run_routine: user_id (keyword-only) is required")
    row = _load_routine_row(name, user_id)
    if not row:
        return {"success": False, "error": f"Routine {name!r} not found"}

    if row["requires_approval"] and not row["approved_at"]:
        return {"success": False, "error": f"Routine {name!r} requires approval"}

    _log.info("Running routine: %s", name)
    try:
        output = _dispatch(name, row)
        _update_last_run(name, user_id)
        _write_routine_audit(name, output, user_id)
        return {"success": True, "output": output}
    except Exception as exc:
        _log.error("Routine %r failed: %s", name, exc)
        return {"success": False, "error": str(exc)}


def approve_routine(name: str, *, user_id: str) -> bool:
    """Mark a routine as approved and start its scheduler job.

    Returns False if the member has no such routine.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("approve_routine: user_id (keyword-only) is required")
    try:
        ms = config.get_metadata_store()
        updated = ms.fetch_one(
            "UPDATE routines SET approved_at = NOW() WHERE name = %s AND user_id = %s "
            "RETURNING name",
            (name, user_id),
        )
        if updated is None:
            _log.info("approve_routine: no routine %r for this member", name)
            return False
        row = _load_routine_row(name, user_id)
        if row:
            spec = _row_to_spec(row)
            _maybe_schedule(spec)
        return True
    except Exception as exc:
        _log.error("approve_routine error: %s", exc)
        return False


def revoke_routine(name: str, *, user_id: str) -> bool:
    """Revoke approval and remove the scheduler job."""
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("revoke_routine: user_id (keyword-only) is required")
    try:
        ms = config.get_metadata_store()
        ms.execute(
            "UPDATE routines SET approved_at = NULL WHERE name = %s AND user_id = %s",
            (name, user_id),
        )
        _unschedule(name, user_id)
        return True
    except Exception as exc:
        _log.error("revoke_routine error: %s", exc)
        return False


def list_routines(*, user_id: str) -> list[dict]:
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("list_routines: user_id (keyword-only) is required")
    try:
        ms = config.get_metadata_store()
        # SCOPE-EXEMPT: `routines` is in plan §2.10's excluded-from-scope
        # list — routines are per-user automation config, not memory
        # content; no `scope` column exists.
        rows = ms.fetch_all(
            "SELECT name, description, schedule_cron, requires_approval, approved_at, "
            "last_run_at, enabled FROM routines WHERE user_id = %s ORDER BY name",
            (user_id,),
        )
        scheduler = config.get_scheduler()
        scheduled = {j.id for j in scheduler.get_jobs()}
        result = []
        for r in rows:
            result.append(
                {
                    "name": r["name"],
                    "description": r["description"],
                    "schedule_cron": r["schedule_cron"],
                    "requires_approval": r["requires_approval"],
                    "approved": r["approved_at"] is not None,
                    "approved_at": r["approved_at"].isoformat() if r["approved_at"] else None,
                    "last_run_at": r["last_run_at"].isoformat() if r["last_run_at"] else None,
                    "enabled": r["enabled"],
                    "scheduled": f"routine_{user_id}_{r['name']}" in scheduled,
                }
            )
        return result
    except Exception as exc:
        _log.error("list_routines error: %s", exc)
        return []


# --------------------------------------------------------------------------
# Built-in routine: weekly_review
# --------------------------------------------------------------------------


def _target_user_ids() -> list[str]:
    """Users that receive built-in per-user routines on this orchestrator."""
    from services.users import count_users
    from services.users import list_users

    if count_users() > 0:
        users = list_users()
        return sorted(u.id for u in users if not u.disabled)
    return ["default"]


def _user_outbox(user_id: str) -> Path:
    """This member's folder under the outbox, created if missing (LUM-959).

    The id must be one plain path component, and the resolved folder must
    sit inside the outbox (a symlink cannot point it elsewhere). Same shape
    as routes/api_v1/ingest.py::_stored_upload_path.
    """
    from services.media_storage import _reject_unsafe_path_component

    _reject_unsafe_path_component(user_id, field="user_id")
    if "\\" in user_id:
        raise ValueError(f"unsafe user_id: {user_id!r}")
    root = _OUTBOX.resolve()
    candidate = (root / user_id).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise ValueError(f"user_id {user_id!r} resolves outside the outbox")
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def _run_weekly_review(*, user_id: str) -> str:
    """Collect week's signals, entities, sessions → JSON + optional LLM prose."""
    from services.context_budget import get_budget
    from services.context_budget import truncate_text

    # Fails before any read or model call when the id is not one safe folder name.
    out_dir = _user_outbox(user_id)

    ms = config.get_metadata_store()

    # Weekly review is a user-facing retrospective; per plan §2.6 retrieval
    # surfaces use the household visibility helper so the user sees their
    # own personal items plus all shared/system items (signals, entities and
    # sessions alike).
    from auth import UserContext
    from visibility import not_hidden_sql
    from visibility import visible_filter

    vis_clause, vis_params = visible_filter(UserContext(user_id=user_id))

    signals = ms.fetch_all(
        "SELECT title, url, content_summary, importance_score, relevance_score, created_at "
        f"FROM signals WHERE {vis_clause} AND NOT sender_hidden "
        "AND created_at >= NOW() - INTERVAL '7 days' "
        "ORDER BY relevance_score DESC LIMIT 10",
        vis_params,
    )

    hidden_clause, hidden_params = not_hidden_sql(user_id)  # LUM-966: Hide
    entities = ms.fetch_all(
        f"SELECT name, entity_type, mention_count FROM entities "
        f"WHERE {vis_clause} AND {hidden_clause} "
        "ORDER BY mention_count DESC LIMIT 10",
        (*vis_params, *hidden_params),
    )

    # 5 most recently updated sessions this member may see: Postgres
    # `sessions` through the same visible_filter as signals and entities
    # above (ADR 015; LUM-959). Fail-soft: [] on a DB error.
    from services.memory import recent_sessions
    from services.memory import without_home_states

    sessions = [
        {
            "session_id": str(s.session_id),
            "summary": without_home_states(s.summary),
            "topics": list(s.topics),
            "scope": s.scope,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
        }
        for s in recent_sessions(limit=5, user_id=user_id)
    ]

    review = {
        "period": "last_7_days",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "signal_count": len(signals),
        "top_signals": [dict(s) for s in signals],
        "top_entities": [dict(e) for e in entities],
        "recent_sessions": sessions,
    }
    review_json = json.dumps(review, default=str, indent=2)

    # Optional LLM prose summary. Plan llm_provider_keys_per_user_migration
    # Pass 2.10: thread user_id so future operators who switch this routine
    # to a cloud model resolve the key per-user. ``llama`` (the current
    # default) has no api_key_env so user_id is a no-op semantically.
    prose = ""
    try:
        from services.connector_credentials import ConnectorNotConfigured
        from services.connector_credentials import CredentialUnavailable
        from services.privacy_mode import resolve_job_model

        # Listed entries are filtered on-box by the resolver (imap signals are in the
        # review); the code default is unconditional, as before. Resolution stays
        # inside this try: a settings hiccup must not fail the whole review.
        job_model = resolve_job_model(
            task_models.resolve_task_model("routine_weekly_review", user_id=user_id), user_id
        )
        if job_model:
            # Apply context budget for the model that runs.
            budget = get_budget(job_model) - 600
            review_json_trimmed = truncate_text(review_json, budget)
            llm = config.get_llm_provider(job_model, user_id=user_id)
            resp = llm.chat(
                messages=[
                    {
                        "role": "user",
                        "content": (
                            "Write a concise 3-5 sentence weekly review summary "
                            "based on this data:\n\n" + review_json_trimmed
                        ),
                    }
                ],
                system="You are a concise analyst. Summarise what happened this week.",
                max_tokens=300,
            )
            prose = resp.text.strip()
    except ConnectorNotConfigured as exc:
        _log.warning(
            "weekly_review: missing per-user credential (user=%s): %s",
            user_id,
            exc,
        )
    except CredentialUnavailable as exc:
        _log.warning(
            "weekly_review: stored credential unusable (user=%s): %s",
            user_id,
            exc,
        )
    except Exception as exc:
        _log.warning("weekly_review: LLM prose generation failed: %s", exc)

    if prose:
        review["prose_summary"] = prose

    # Save to this member's own folder under the outbox.
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out_path = out_dir / f"weekly_review_{date_str}.json"
    out_path.write_text(json.dumps(review, default=str, indent=2))
    _log.info("weekly_review saved: %s", out_path)
    return str(out_path)


# --------------------------------------------------------------------------
# Built-in routine: inbox_digest
# --------------------------------------------------------------------------


def _run_inbox_digest(*, user_id: str) -> str:
    """List new inbox files with metadata → JSON in outbox."""
    inbox = config.get_inbox_path()
    if not inbox.exists():
        return "Inbox directory not found"

    files = []
    for f in sorted(inbox.iterdir()):
        if not f.is_file():
            continue
        stat = f.stat()
        files.append(
            {
                "name": f.name,
                "type": f.suffix,
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
        )

    digest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inbox_count": len(files),
        "files": files,
    }

    # Flat on purpose: the inbox is household-wide (LUMOGIS_INBOX_PATH), so every
    # member's digest is identical and the overwrite loses nothing. If the inbox
    # ever becomes per-member, write to _user_outbox(user_id) like weekly_review
    # (LUM-959).
    _OUTBOX.mkdir(parents=True, exist_ok=True)
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out_path = _OUTBOX / f"inbox_digest_{date_str}.json"
    out_path.write_text(json.dumps(digest, indent=2))
    _log.info("inbox_digest saved: %s (%d files)", out_path, len(files))
    return str(out_path)


# --------------------------------------------------------------------------
# Dispatcher
# --------------------------------------------------------------------------

_BUILTIN_HANDLERS: dict[str, callable] = {
    "weekly_review": _run_weekly_review,
    "inbox_digest": _run_inbox_digest,
}


def _dispatch(name: str, row: dict) -> str:
    """Call the built-in handler or execute steps via executor.

    The ``routines`` row always carries a ``user_id`` (NOT NULL column),
    so we read it directly. If the row arrives without one we crash —
    this is a bug in whoever wrote the row, not a state we should
    silently paper over with a "default" fallback.
    """
    user_id = row["user_id"]
    if name in _BUILTIN_HANDLERS:
        return _BUILTIN_HANDLERS[name](user_id=user_id)

    from actions.executor import execute

    steps = row.get("steps") or []
    outputs = []
    for step in steps:
        action_name = step.get("action_name")
        step_input = step.get("input", {})
        if not action_name:
            continue
        result = execute(action_name, step_input, user_id=user_id)
        outputs.append(f"{action_name}: {'OK' if result.success else result.error}")
    return "; ".join(outputs) or "no steps"


# --------------------------------------------------------------------------
# Scheduling helpers
# --------------------------------------------------------------------------


def _maybe_schedule(spec: RoutineSpec) -> None:
    """Make the scheduler job match the spec.

    Remove any existing job, then add one if the routine is enabled, approved (or
    not approval-required), has a five-field cron, and the scheduler is running.
    """
    _unschedule(spec.name, spec.user_id)
    if not spec.enabled:
        return
    if spec.requires_approval and not spec.approved_at:
        return

    scheduler = config.get_scheduler()
    if not scheduler.running:
        return

    job_id = f"routine_{spec.user_id}_{spec.name}"

    parts = spec.schedule_cron.split()
    if len(parts) != 5:
        _log.warning("Invalid cron for routine %r: %r", spec.name, spec.schedule_cron)
        return

    minute, hour, day, month, day_of_week = parts
    scheduler.add_job(
        _job_callback,
        trigger="cron",
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=day_of_week,
        args=[spec.name, spec.user_id],
        id=job_id,
        name=f"Routine: {spec.name} ({spec.user_id})",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _routine_jobs[(spec.name, spec.user_id)] = job_id
    _log.info(
        "Scheduled routine %r for user %r (cron=%r)", spec.name, spec.user_id, spec.schedule_cron
    )


def _unschedule(name: str, user_id: str) -> None:
    try:
        scheduler = config.get_scheduler()
        job_id = f"routine_{user_id}_{name}"
        job = scheduler.get_job(job_id)
        if job:
            job.remove()
        _routine_jobs.pop((name, user_id), None)
    except Exception:
        pass


def _job_callback(name: str, user_id: str) -> None:
    run_routine(name, user_id=user_id)


# --------------------------------------------------------------------------
# DB helpers
# --------------------------------------------------------------------------


def _ensure_weekly_review() -> None:
    try:
        for uid in _target_user_ids():
            spec = RoutineSpec(
                name="weekly_review",
                description=(
                    "Collects the week's signals, entities, and session "
                    "summaries you can see into a structured JSON report "
                    "saved to your own folder in ai-workspace/outbox/."
                ),
                schedule_cron="0 18 * * 0",  # Sunday 18:00
                user_id=uid,
                steps=[{"action_name": "__builtin__weekly_review"}],
                requires_approval=True,
                enabled=True,
            )
            try:
                register_routine(spec)
            except Exception as exc:
                _log.warning("weekly_review registration error for %r: %s", uid, exc)
    except Exception as exc:
        _log.warning("weekly_review fan-out error: %s", exc)


def _ensure_inbox_digest() -> None:
    briefing_time = os.environ.get("DIGEST_TIME", "08:00")
    try:
        h_str, m_str = briefing_time.split(":")
        h, m = int(h_str), int(m_str)
        m -= 30
        if m < 0:
            m += 60
            h = (h - 1) % 24
    except Exception:
        h, m = 7, 30

    try:
        for uid in _target_user_ids():
            spec = RoutineSpec(
                name="inbox_digest",
                description=(
                    "Daily listing of new inbox files with metadata, saved to ai-workspace/outbox/."
                ),
                schedule_cron=f"{m} {h} * * *",  # daily at DIGEST_TIME - 30min
                user_id=uid,
                steps=[{"action_name": "__builtin__inbox_digest"}],
                requires_approval=False,
                approved_at=datetime.now(timezone.utc),  # auto-approved
                enabled=True,
            )
            try:
                register_routine(spec)
            except Exception as exc:
                _log.warning("inbox_digest registration error for %r: %s", uid, exc)
    except Exception as exc:
        _log.warning("inbox_digest fan-out error: %s", exc)


def _load_routine_row(name: str, user_id: str) -> Optional[dict]:
    try:
        ms = config.get_metadata_store()
        return ms.fetch_one(
            "SELECT name, description, schedule_cron, steps, requires_approval, "
            "approved_at, last_run_at, enabled, user_id FROM routines "
            "WHERE name = %s AND user_id = %s",
            (name, user_id),
        )
    except Exception:
        return None


def _row_to_spec(row: dict) -> RoutineSpec:
    steps = row.get("steps") or []
    if isinstance(steps, str):
        import json as _json

        steps = _json.loads(steps)
    return RoutineSpec(
        name=row["name"],
        description=row.get("description", ""),
        schedule_cron=row.get("schedule_cron", ""),
        user_id=row["user_id"],
        steps=steps,
        requires_approval=row.get("requires_approval", True),
        approved_at=row.get("approved_at"),
        last_run_at=row.get("last_run_at"),
        enabled=row.get("enabled", True),
    )


def _update_last_run(name: str, user_id: str) -> None:
    try:
        ms = config.get_metadata_store()
        ms.execute(
            "UPDATE routines SET last_run_at = NOW() WHERE name = %s AND user_id = %s",
            (name, user_id),
        )
    except Exception as exc:
        _log.debug("update last_run_at error: %s", exc)


def _write_routine_audit(name: str, output: str, user_id: str) -> None:
    from actions.audit import write_audit
    from models.actions import AuditEntry

    entry = AuditEntry(
        action_name=f"routine:{name}",
        connector="routines",
        mode="DO",
        input_summary=f"Routine {name!r} triggered",
        result_summary=output[:500],
        executed_at=datetime.now(timezone.utc),
        user_id=user_id,
    )
    write_audit(entry)
