# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-646 — chunked inbox cleanup: date-range passes + a separate "empty spam to Trash".

On-demand, per-mailbox, re-runnable. Two job kinds (``email_cleanup_job.kind``):

* ``window`` — process a custom ``[window_start, window_end]`` date range: read it
  (reusing the LUM-644 ``backfill_slice``), sort it with today's rules and labels into a
  proposal, and only after the user approves it label and move mail. Nothing is written to
  the mailbox before that. **Never trashes INBOX mail** (bulk ≠ spam, ADR LUM-647).
* ``spam`` — empty the provider's ``\\Junk`` special-use folder to ``\\Trash`` (the only
  destructive path; provider-confirmed spam; reversible).

Execution + reversal ride the LUM-645 ``email_organize_log`` ledger, but every cleanup-written
row carries this job's id in ``cleanup_job_id`` so a **job-scoped** undo reverses only this
job's rows — never a row the standing organize owns. Heavy IMAP work runs on the feed tick
(``run_cleanup_tick``); routes only enqueue.
"""

from __future__ import annotations

import json
import logging
import math
import time
from datetime import date
from typing import Optional

import config
from services import email_folders
from services import email_organize as eo

_log = logging.getLogger(__name__)

_TICK_LIMIT = 200
_UNDO_MAX_TICKS = 20  # bound the 'undoing' state so an irreversible message can't wedge a job
_TRIES = 3  # per label or move, before the mail is left alone
_SPAM_GIVE_UP = 3  # spam mails given up with none moved in between: the folder is the trouble
# Sorting asks the model about most mail; on a slow computer a check must still end.
_SORT_BUDGET_SECONDS = 600
_EPOCH = date(1970, 1, 1)
_ACTIVE_STATES = ("pending", "backfilling", "ready", "executing", "undoing")


class CleanupError(Exception):
    """Raised for caller-facing conditions (mapped to HTTP status by the route)."""

    def __init__(self, code: str, status: int = 409, detail: Optional[dict] = None):
        super().__init__(code)
        self.code = code
        self.status = status
        # LUM-729: a refusal the user is expected to ACT on needs to say what
        # will happen, not just name itself. `detail` carries the full body when
        # there is one; the route falls back to `{"code": ...}` for the rest,
        # which are diagnostics rather than decisions.
        self.detail = detail


# ---- helpers --------------------------------------------------------------


def _synthetic_url(source_id: str, uidvalidity: int, uid: int) -> str:
    return f"imap://{source_id}/{uidvalidity}/{uid}"


def _uid_from_url(url: str) -> int | None:
    from actions.handlers.imap_writeback import _parse_imap_url

    parsed = _parse_imap_url(url)
    return parsed[2] if parsed else None


def _active_job(ms, source_id: str) -> dict | None:
    return ms.fetch_one(
        "SELECT * FROM email_cleanup_job WHERE source_id = %s "
        "AND state = ANY(%s) ORDER BY created_at DESC LIMIT 1",
        (str(source_id), list(_ACTIVE_STATES)),
    )


def cancel_active_jobs_for_source(source_id: str, user_id: str) -> int:
    """Force any non-terminal job for ``source_id`` to ``failed`` (LUM-701).

    ``email_cleanup_job.source_id`` carries no FK to ``sources`` (migration
    061), so removing the mailbox would otherwise leave an active job ticking
    forever against a row that no longer exists — every tick's
    ``eo._adapter_for`` raises ``PermanentActionError``, which the feed-monitor
    poll wrapper swallows silently. Call this from the mailbox-delete route
    before the ``sources`` row is removed. Returns the number of jobs cancelled.
    """
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        "UPDATE email_cleanup_job SET state = 'failed', updated_at = NOW() "
        "WHERE source_id = %s AND user_id = %s AND state = ANY(%s) "
        "RETURNING id",
        (str(source_id), user_id, list(_ACTIVE_STATES)),
    )
    return len(rows or [])


def _owned_job(ms, job_id: str, user_id: str, source_id: str) -> dict | None:
    # A job UUID alone never authorizes: re-check user_id + source_id (the route already
    # resolved+authorized source_id, this guards a guessed job UUID crossing users/sources).
    return ms.fetch_one(
        "SELECT * FROM email_cleanup_job WHERE id = %s AND user_id = %s AND source_id = %s",
        (job_id, user_id, str(source_id)),
    )


def _known_mail(ms, url: str, user_id: str) -> dict | None:
    # The owner's own row: a household copy of the mail has the same url.
    return ms.fetch_one(
        "SELECT signal_id, category, extra_labels, sender_hidden, sorted_by_user FROM signals "
        "WHERE url = %s AND user_id = %s AND scope = 'personal' LIMIT 1",
        (url, user_id),
    )


def _set_state(ms, job, state: str) -> None:
    """Move a job on from the state this tick loaded. If a person pressed undo in the
    meantime the row no longer has that state, and their choice stands."""
    ms.execute(
        "UPDATE email_cleanup_job SET state = %s, updated_at = NOW() WHERE id = %s AND state = %s",
        (state, job["id"], job["state"]),
    )


def _insert_job(ms, query: str, params: tuple) -> dict:
    try:
        row = ms.fetch_one(query, params)
    except eo._UniqueViolation as exc:  # another start won between the check and the insert
        raise CleanupError("cleanup_active", 409) from exc
    return {"job_id": str(row["id"]), "state": "backfilling"}


def _unreversed(ms, job_id, ops: list[str]) -> int:
    row = ms.fetch_one(
        "SELECT COUNT(*) AS n FROM email_organize_log "
        "WHERE cleanup_job_id = %s AND reversed_at IS NULL AND op = ANY(%s)",
        (str(job_id), ops),
    )
    return int(row["n"]) if row else 0


def _seed_folder(source_id: str, user_id: str, role: str | None) -> tuple[str | None, int, int]:
    """Open a short read session and return ``(folder, uidvalidity, max_uid)``. ``role``
    None → INBOX (``folder`` is 'INBOX'); otherwise resolve the SPECIAL-USE role folder
    (``folder`` None if the server advertises none)."""
    adapter = eo._adapter_for(source_id, user_id)
    if role is None:
        uidvalidity, max_uid = adapter.inbox_seed()
        return "INBOX", uidvalidity, max_uid
    client = adapter.organize_session()
    try:
        folder = adapter._role_folder(client, role)
        if folder is None:
            return None, 0, 0
        uidvalidity, uidnext = adapter.folder_uidnext(client, folder)
        return folder, uidvalidity, max(uidnext - 1, 0)
    finally:
        adapter.close_session(client)


# ---- start / approve / undo (route-facing, no heavy IMAP on the request path) ----


def start_job(source_id: str, user_id: str, window_start, window_end) -> dict:
    ms = config.get_metadata_store()
    if _active_job(ms, source_id) is not None:
        raise CleanupError("cleanup_active", 409)
    _folder, uidvalidity, max_uid = _seed_folder(source_id, user_id, None)  # INBOX
    return _insert_job(
        ms,
        "INSERT INTO email_cleanup_job "
        "(user_id, source_id, kind, window_start, window_end, state, "
        " backfill_max_uid, backfill_uidvalidity) "
        "VALUES (%s, %s, 'window', %s, %s, 'backfilling', %s, %s) RETURNING id",
        (user_id, str(source_id), window_start, window_end, max_uid, uidvalidity),
    )


def _folder_count(client, folder: str) -> int:
    return int(client.select_folder(folder, readonly=True)[b"EXISTS"])


def spam_folder_count(source_id: str, user_id: str) -> dict:
    adapter = eo._adapter_for(source_id, user_id)
    client = adapter.organize_session()
    try:
        junk = adapter._role_folder(client, "junk")
        trash = adapter._role_folder(client, "trash")
        count = 0
        if junk is not None:
            count = _folder_count(client, junk)
        return {"spam_count": count, "trash_available": trash is not None}
    finally:
        adapter.close_session(client)


def start_spam_job(source_id: str, user_id: str) -> dict:
    ms = config.get_metadata_store()
    if _active_job(ms, source_id) is not None:
        raise CleanupError("cleanup_active", 409)
    folder, uidvalidity, max_uid = _seed_folder(source_id, user_id, "junk")
    if folder is None:
        raise CleanupError("no_spam_folder", 409)
    return _insert_job(
        ms,
        "INSERT INTO email_cleanup_job "
        "(user_id, source_id, kind, state, backfill_max_uid, backfill_uidvalidity) "
        "VALUES (%s, %s, 'spam', 'backfilling', %s, %s) RETURNING id",
        (user_id, str(source_id), max_uid, uidvalidity),
    )


def approve(
    job_id: str,
    user_id: str,
    source_id: str,
    actions: list[dict],
    acknowledge_external_consumer: bool = False,
    remember: bool = False,
) -> dict:
    ms = config.get_metadata_store()
    job = _owned_job(ms, job_id, user_id, source_id)
    if job is None:
        raise CleanupError("not_found", 404)
    if job["state"] != "ready":
        raise CleanupError("job_not_ready", 409)
    in_job = {
        r["category"]
        for r in ms.fetch_all(
            "SELECT DISTINCT category FROM email_cleanup_item WHERE job_id = %s", (job_id,)
        )
    }
    label_visible = _label_visible_for_job(ms, job)
    from services import email_taxonomy

    enabled = email_taxonomy.enabled_slugs(user_id)
    # Keep what can be done: a category of this job, not 'other', still switched on.
    clean = []
    for a in actions:
        cat = a.get("category")
        if cat not in in_job or cat not in enabled or cat == "other":
            continue
        label = bool(a.get("label")) and label_visible
        # People stay in the inbox, whatever the page sends.
        move = bool(a.get("move")) and email_taxonomy.category_of(user_id, cat) != eo._PEOPLE
        if label or move:
            clean.append({"category": cat, "label": label, "move": move})
    label_cats = [a["category"] for a in clean if a["label"]]
    move_cats = [a["category"] for a in clean if a["move"]]
    remember = remember and bool(clean)
    # LUM-729: the second arming point. This SCHEDULES the move rather than
    # performing it — `_run_window_execute` does the IMAP work on a later feed
    # tick — but this is the sole writer of 'executing' and therefore the moment
    # of consent, which is where a consent gate belongs. Gating the organize
    # route and not this one would fix the door and leave the window open.
    #
    # Only when something actually moves: an approval of nothing but labels
    # takes no mail out of INBOX and has nothing to warn about.
    if move_cats and not acknowledge_external_consumer:
        from services import external_consumer_guard as ecg

        if ecg.has_external_consumer(user_id):
            raise CleanupError(
                ecg.STARVATION_CODE, 422, detail=ecg.refusal_detail(ecg.ARM_BULK_MOVE)
            )
    with ms.transaction():
        # Nothing to do: finish now, so the next clean-up can start straight away.
        row = ms.fetch_one(
            "UPDATE email_cleanup_job SET approved_actions = %s::jsonb, state = %s, "
            "remember = %s, updated_at = NOW() WHERE id = %s AND state = 'ready' RETURNING id",
            (json.dumps(clean), "executing" if clean else "done", remember, job_id),
        )
        if row is None:  # undone from another tab or device since the check above
            raise CleanupError("job_not_ready", 409)
        if clean:
            # A proposal from before the user moved the mail themselves is out of date.
            ms.execute(
                "DELETE FROM email_cleanup_item i USING signals s "
                "WHERE i.job_id = %s AND i.signal_url = s.url AND s.user_id = %s "
                "AND s.sorted_by_user AND s.category = ANY(%s) AND s.category <> i.category "
                "AND NOT s.sender_hidden",
                (job_id, user_id, list(enabled)),
            )
            # A further label switched off since the clean-up read the mail isn't set.
            ms.execute(
                "UPDATE email_cleanup_item SET extra_labels = ARRAY("
                "SELECT x FROM unnest(extra_labels) WITH ORDINALITY u(x, n) "
                "WHERE x = ANY(%s) ORDER BY n) WHERE job_id = %s",
                (list(enabled), job_id),
            )
            # SCOPE-EXEMPT: the owner's rows for mail of their own job, household copy
            # included, as relabelling does.
            ms.execute(
                "UPDATE signals s SET category = i.category, extra_labels = i.extra_labels, "
                "sort_rule_id = i.rule_id FROM email_cleanup_item i "
                "WHERE i.job_id = %s AND i.signal_url = s.url AND s.user_id = %s "
                "AND i.category = ANY(%s) "
                "AND (s.category <> i.category OR s.extra_labels <> i.extra_labels)",
                (job_id, user_id, [a["category"] for a in clean]),
            )
            ms.execute(
                "UPDATE email_cleanup_item SET label_tries_left = %s "
                "WHERE job_id = %s AND category = ANY(%s)",
                (_TRIES, job_id, label_cats),
            )
            ms.execute(
                "UPDATE email_cleanup_item SET move_tries_left = %s "
                "WHERE job_id = %s AND category = ANY(%s)",
                (_TRIES, job_id, move_cats),
            )
            # An old folder question gets its 7 days again, now that mail waits for it.
            ms.execute(
                "UPDATE email_mailbox_folder SET updated_at = NOW() "
                "WHERE source_id = %s AND status IN ('ask', 'refused')",
                (str(source_id),),
            )
            if remember:
                eo.remember(source_id, label_cats, move_cats)
    if remember:
        eo.invalidate_opt_in_cache(source_id)
    return {"approved": len(clean)}


def undo_job(job_id: str, user_id: str, source_id: str, ops: list[str]) -> dict:
    ms = config.get_metadata_store()
    job = _owned_job(ms, job_id, user_id, source_id)
    if job is None:
        raise CleanupError("not_found", 404)
    valid = [o for o in ops if o in (eo._LABEL, eo._MOVE, eo._TRASH)] or [
        eo._LABEL,
        eo._MOVE,
        eo._TRASH,
    ]
    # Waiting for a choice or finished, with nothing to take back: close it now. In any
    # other state a mail check may be writing at this moment, so the next one closes it.
    if job["state"] in ("ready", "done", "failed") and _unreversed(ms, job_id, valid) == 0:
        closed = ms.fetch_one(
            "UPDATE email_cleanup_job SET undo_ops = NULL, state = 'done', updated_at = NOW() "
            "WHERE id = %s AND state = %s RETURNING id",
            (job_id, job["state"]),
        )
        if closed is None:  # a choice was made from another tab or device meanwhile
            raise CleanupError("job_not_ready", 409)
        _restore_categories(ms, job)
        return {"undo_pending": False}
    try:
        ms.execute(
            "UPDATE email_cleanup_job SET undo_ops = %s, undo_ticks = 0, state = 'undoing', "
            "updated_at = NOW() WHERE id = %s",
            (valid, job_id),
        )
    except eo._UniqueViolation as exc:  # an older job, while another one is open
        raise CleanupError("cleanup_active", 409) from exc
    return {"undo_pending": True}


def latest_job(source_id: str, user_id: str) -> dict:
    """The mailbox's open job, else its newest one, so the page can show it again."""
    ms = config.get_metadata_store()
    job = ms.fetch_one(
        "SELECT * FROM email_cleanup_job WHERE source_id = %s AND user_id = %s "
        "ORDER BY (state = ANY(%s)) DESC, created_at DESC LIMIT 1",
        (str(source_id), user_id, list(_ACTIVE_STATES)),
    )
    return {"job": _summarise(ms, job, user_id) if job else None}


def job_summary(job_id: str, user_id: str, source_id: str) -> dict:
    ms = config.get_metadata_store()
    job = _owned_job(ms, job_id, user_id, source_id)
    if job is None:
        raise CleanupError("not_found", 404)
    return _summarise(ms, job, user_id)


def _summarise(ms, job: dict, user_id: str) -> dict:
    max_uid = int(job["backfill_max_uid"] or 0)
    cursor = int(job["backfill_cursor"] or 0)
    progress = (
        1.0
        if job["state"] in ("ready", "done", "failed")
        else (min(cursor / max_uid, 1.0) if max_uid > 0 else 0.0)
    )
    unreversed = _unreversed(ms, job["id"], [eo._LABEL, eo._MOVE, eo._TRASH])
    base = {
        "job_id": str(job["id"]),
        "created_at": job["created_at"].isoformat() if job.get("created_at") else None,
        "state": job["state"],
        "kind": job["kind"],
        "progress": round(progress, 3),
        "reversed": int(job.get("reversed") or 0),
        "unreversed": unreversed,
        "undoable": job["state"] != "undoing"
        and (job["state"] in _ACTIVE_STATES or unreversed > 0),
        "remember": bool(job.get("remember")),
        "not_changed": int(job.get("not_changed") or 0),
        "folders_waiting": _folders_waiting(ms, job),
    }
    if job["kind"] == "spam":
        base["spam_count"] = int(job["executed"] or 0)
        return base
    grouped = ms.fetch_all(
        "SELECT category, COUNT(*) AS n FROM email_cleanup_item "
        "WHERE job_id = %s AND category <> '' GROUP BY category ORDER BY category",
        (job["id"],),
    )
    label_visible = _label_visible_for_job(ms, job)
    from services import email_taxonomy

    enabled = email_taxonomy.enabled_slugs(user_id)
    proposals = []
    for g in grouped:
        cat = g["category"]
        label = eo._label_for(user_id, cat)
        usable = bool(label) and cat in enabled and cat != "other"
        top = email_taxonomy.category_of(user_id, cat)
        proposals.append(
            {
                "category": cat,
                "label": label,
                "top_category": top,
                "top_category_label": eo._label_for(user_id, top),
                "count": int(g["n"]),
                "label_visible": label_visible,
                "can_label": label_visible and usable,
                "can_move": usable and top != eo._PEOPLE,
            }
        )
    base.update(
        {
            "window": {
                "start": str(job["window_start"]) if job["window_start"] else None,
                "end": str(job["window_end"]) if job["window_end"] else None,
            },
            "counts": {
                "scanned": int(job["scanned"] or 0),
                "classified": int(job["classified"] or 0),
                "labeled": int(job["labeled"] or 0),
                "executed": int(job["executed"] or 0),
            },
            "proposals": proposals,
        }
    )
    return base


def _folders_waiting(ms, job) -> int:
    """Open folder questions that hold up this job's approved mail."""
    if job["state"] != "executing":
        return 0
    rows = ms.fetch_all(
        "SELECT DISTINCT category FROM email_cleanup_item "
        "WHERE job_id = %s AND (label_tries_left > 0 OR move_tries_left > 0)",
        (job["id"],),
    )
    slugs = [r["category"] for r in rows or []]
    return email_folders.open_questions(ms, job["user_id"], str(job["source_id"]), slugs)


def _label_visible_for_job(ms, job) -> bool:
    row = ms.fetch_one("SELECT url FROM sources WHERE id::text = %s", (str(job["source_id"]),))
    if not row:
        return False
    from urllib.parse import urlparse

    from services import email_providers

    host = urlparse(row.get("url") or "").hostname or ""
    return email_providers.label_visible_for_host(host)


def job_items(
    job_id: str, user_id: str, source_id: str, category: str, limit: int, offset: int
) -> dict:
    """The mails behind one line of the proposal, one row per mail."""
    ms = config.get_metadata_store()
    if _owned_job(ms, job_id, user_id, source_id) is None:
        raise CleanupError("not_found", 404)
    where = (
        "FROM email_cleanup_item i JOIN signals s "
        "ON s.url = i.signal_url AND s.user_id = %s AND s.scope = 'personal' "
        "WHERE i.job_id = %s AND i.category = %s AND NOT s.sender_hidden"
    )
    params = (user_id, job_id, category)
    total = ms.fetch_one(f"SELECT COUNT(*) AS n {where}", params)
    rows = ms.fetch_all(
        "SELECT s.signal_id::text AS signal_id, s.from_display, s.from_addr, s.title, "
        f"i.reason, i.rule_id {where} ORDER BY i.signal_url LIMIT %s OFFSET %s",
        (*params, limit, offset),
    )
    from services import email_taxonomy

    rules = {r["rule_id"]: r["match"] for r in email_taxonomy.list_rules(user_id)}
    items = []
    for r in rows:
        rule_id = r.pop("rule_id")
        r["rule"] = {"match": rules[rule_id]} if rule_id in rules else None
        items.append(r)
    return {"items": items, "total": int(total["n"])}


# ---- the feed-tick driver -------------------------------------------------


def run_cleanup_tick(source, *, may_store: bool = True) -> dict:
    """Advance the source's active cleanup job by one bounded step. Early-returns when
    no job is active (one indexed read), so idle mailboxes pay ~nothing. Best-effort —
    never raises to the caller (wrapped by feed_monitor). ``may_store=False`` leaves
    the reading of old mail for later."""
    ms = config.get_metadata_store()
    job = _active_job(ms, str(source.id))
    if job is None:
        return {}
    state = job["state"]
    if state == "undoing":
        return _run_undo(ms, source, job)
    if job["kind"] == "spam":
        return _run_spam_walk(ms, source, job) if state == "backfilling" else {}
    # window
    if state == "backfilling":
        # It would store mail that still waits for its text.
        return _run_window_backfill(ms, source, job) if may_store else {}
    if state == "executing":
        return _run_window_execute(ms, source, job)
    return {}


def _sort_known(user_id: str, source_id: str, raw, row: dict, taxonomy, profile):
    """``(category, reason, rule_id, extra_labels)`` for mail Lumogis already has, sorted
    the way new mail would be today."""
    from services.signal_processor import _extract_sender
    from services.signal_processor import _extract_sender_name

    from services import email_sorter

    ms = config.get_metadata_store()
    stored = ms.fetch_one(
        "SELECT text FROM email_body_text WHERE signal_id = %s AND user_id = %s",
        (row["signal_id"], user_id),
    )
    sender = _extract_sender(raw.headers)
    found = email_sorter.sort_mail(
        user_id=user_id,
        source_id=source_id,
        title=raw.title,
        headers=raw.headers,
        sender=sender,
        sender_name=_extract_sender_name(raw.headers),
        body=(stored or {}).get("text") or "",
        known=email_sorter.known_person(user_id, sender, profile),
    )
    if found.reason == "none":
        return _kept(row, taxonomy)
    return found.slug, found.reason, found.rule_id, found.labels


def _kept(row: dict, taxonomy) -> tuple:
    """The stored category and labels stay while they are still enabled."""
    stored = row["category"] or ""
    if stored in taxonomy and stored != "other":
        extra = [x for x in row.get("extra_labels") or [] if x in taxonomy]
        return stored, "earlier", None, extra
    return "other", "none", None, []


def _run_window_backfill(ms, source, job) -> dict:
    since = job["window_start"] or _EPOCH
    before = job["window_end"]
    after = int(job["backfill_cursor"] or 0)
    max_uid = int(job["backfill_max_uid"] or 0)
    if max_uid <= 0:
        _set_state(ms, job, "ready")
        return {"state": "ready"}
    from services.signal_processor import _extract_message_id
    from services.signal_processor import _extract_sender
    from services.signal_processor import _load_profile
    from services.signal_processor import mailbox_removed
    from services.signal_processor import process_signal

    from services import email_taxonomy

    # Before anything is read, so that nothing which fails for every mail can come
    # between storing one and writing its item.
    try:
        taxonomy = email_taxonomy.enabled_slugs(source.user_id)
        profile = _load_profile(source.user_id)
    except Exception as exc:  # noqa: BLE001 - transient; retried next tick
        _log.warning(
            "email_cleanup_taxonomy_error source_id=%s type=%s", source.id, type(exc).__name__
        )
        return {}
    adapter = eo._adapter_for(str(source.id), source.user_id)
    try:
        uidvalidity, signals, _advance, empty = adapter.backfill_slice(
            since=since, before=before, after_uid=after, max_uid=max_uid
        )
    except Exception as exc:  # noqa: BLE001 - transient; retried next tick
        _log.warning(
            "email_cleanup_backfill_error source_id=%s type=%s", source.id, type(exc).__name__
        )
        return {}
    if job["backfill_uidvalidity"] and uidvalidity != int(job["backfill_uidvalidity"]):
        try:
            nv, nmax = adapter.inbox_seed()
            ms.execute(
                "UPDATE email_cleanup_job SET backfill_cursor = 0, backfill_max_uid = %s, "
                "backfill_uidvalidity = %s, updated_at = NOW() WHERE id = %s",
                (nmax, nv, job["id"]),
            )
        except Exception:  # noqa: BLE001
            _log.warning("email_cleanup_reseed_error source_id=%s", source.id)
        return {}
    if empty:
        _set_state(ms, job, "ready")
        return {"state": "ready"}

    safe = after
    read = sorted_n = 0
    started = time.monotonic()
    for raw in signals:
        if read and time.monotonic() - started > _SORT_BUDGET_SECONDS:
            break  # the cursor keeps the place for the next check
        uid = _uid_from_url(raw.url)
        if uid is None:
            continue
        if mailbox_removed(source.id):
            return {}
        row = _known_mail(ms, raw.url, source.user_id)
        if row is None:
            try:
                message_id = _extract_message_id(raw.headers)
                sender = _extract_sender(raw.headers)
                if eo.came_back(
                    ms, adapter, str(source.id), source.user_id, raw.url, message_id, sender
                ):
                    row = _known_mail(ms, raw.url, source.user_id)
            except Exception as exc:  # noqa: BLE001 - retried next tick
                _log.warning(
                    "email_cleanup_came_back_error source_id=%s uid=%s type=%s",
                    source.id,
                    uid,
                    type(exc).__name__,
                )
                break
        if row and row["sender_hidden"]:  # stored for search only: not for the model
            safe = max(safe, uid)
            read += 1
            continue
        if row is None:
            try:
                signal = process_signal(raw, user_id=source.user_id)
                row = _known_mail(ms, raw.url, source.user_id)
                if row is None:  # the database refuses this one mail: step over it
                    safe = max(safe, uid)
                    read += 1
                    continue
            except Exception as exc:  # noqa: BLE001 - retried next tick
                _log.error(
                    "email_cleanup_persist_error source_id=%s uid=%s type=%s",
                    source.id,
                    uid,
                    type(exc).__name__,
                )
                break
            found = (
                row["category"] or "",
                signal.sort_reason,
                signal.sort_rule_id,
                list(row.get("extra_labels") or []),
            )
        elif row.get("sorted_by_user") and row["category"] in taxonomy:
            found = row["category"], "moved", None, list(row.get("extra_labels") or [])
        else:
            try:
                found = _sort_known(source.user_id, str(source.id), raw, row, taxonomy, profile)
            except Exception as exc:  # noqa: BLE001 - keep what is stored, walk on
                _log.warning(
                    "email_cleanup_sort_error source_id=%s uid=%s type=%s",
                    source.id,
                    uid,
                    type(exc).__name__,
                )
                found = _kept(row, taxonomy)
        # Hidden senders' mail is stored for search only: no label, no move.
        if not row["sender_hidden"]:
            category, reason, rule_id, extra = found
            ms.execute(
                "INSERT INTO email_cleanup_item "
                "(job_id, signal_url, category, extra_labels, previous_category, "
                "previous_extra_labels, reason, rule_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (job_id, signal_url) DO UPDATE SET category = EXCLUDED.category, "
                "extra_labels = EXCLUDED.extra_labels, "
                "reason = EXCLUDED.reason, rule_id = EXCLUDED.rule_id",
                (
                    job["id"],
                    raw.url,
                    category,
                    extra,
                    row["category"] or "",
                    list(row.get("extra_labels") or []),
                    reason,
                    rule_id,
                ),
            )
            sorted_n += 1
        safe = max(safe, uid)
        read += 1

    ms.execute(
        "UPDATE email_cleanup_job SET backfill_cursor = %s, backfill_uidvalidity = %s, "
        "scanned = scanned + %s, classified = classified + %s, updated_at = NOW() WHERE id = %s",
        (safe, uidvalidity, read, sorted_n, job["id"]),
    )
    return {"scanned": read}


def _active_label(ms, signal_url: str, user_id: str) -> dict | None:
    return ms.fetch_one(
        "SELECT id, signal_url, target, label_kind, reverse_token FROM email_organize_log "
        "WHERE signal_url = %s AND user_id = %s AND op = 'label' AND reversed_at IS NULL",
        (signal_url, user_id),
    )


def _has_label(ms, row: dict | None, apply: dict) -> bool:
    """Whether the mail's active label row holds exactly the labels it should get."""
    from adapters.email_imap_source import EmailImapSource

    if row is None:
        return False
    token = row.get("reverse_token") or {}
    have = set(token.get("targets") or [row["target"]])
    source_id, user_id, slug = apply["source_id"], apply["user_id"], apply["slug"]
    slugs = [slug, *eo._further(user_id, slug, apply.get("extra"))]
    if row["label_kind"] == "keyword":
        return have == {EmailImapSource.organize_label_target("keyword", s, "") for s in slugs}
    waiting = email_folders.waiting_slugs(ms, user_id, source_id)
    slugs = [slug, *(s for s in slugs[1:] if s not in waiting)]
    return have == {email_folders.known_path(ms, source_id, s) for s in slugs}


def _label_one(ms, adapter, client, apply: dict) -> str:
    """Give one mail its labels, taking off other Lumogis labels.
    ``"written"``, ``"skipped"`` (it has them already), ``"waiting"``, ``"refused"`` or
    ``"failed"``."""
    url = apply["signal_url"]
    old = _active_label(ms, url, apply["user_id"])
    if old is None:
        return eo._safe_apply(adapter, client=client, op=eo._LABEL, **apply)
    if _has_label(ms, old, apply):
        return "skipped"
    try:
        return _relabel(ms, adapter, client, old, apply)
    except Exception as exc:  # noqa: BLE001 - reported as this mail's outcome
        _log.warning("email_cleanup_relabel_failed url=%s type=%s", url, type(exc).__name__)
        return "refused" if isinstance(exc, eo.PermanentActionError) else "failed"


def _relabel(ms, adapter, client, old: dict, apply: dict) -> str:
    """Swap the labels in one step, the new ones on first: a failure leaves the old, and
    no row that looks as if the user had taken the label back."""
    token = eo._json(old["reverse_token"], {})
    source_id, user_id = apply["source_id"], apply["user_id"]
    pairs = eo.label_pairs(
        ms, adapter, client, source_id, user_id, apply["slug"], apply.get("extra")
    )
    if pairs is None:
        return "waiting"
    put = eo.swap_labels(
        adapter,
        client,
        token.get("mailbox", "INBOX"),
        token.get("message_id"),
        token.get("added", [old["target"]]),
        pairs,
    )
    new = {**token, **put}
    with ms.transaction():
        ms.execute("UPDATE email_organize_log SET reversed_at = NOW() WHERE id = %s", (old["id"],))
        ms.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
            "label_kind, reverse_token, cleanup_job_id) "
            "VALUES (%s, %s, %s, 'label', %s, %s, %s::jsonb, %s)",
            (
                user_id,
                source_id,
                apply["signal_url"],
                put["target"],
                put["label_kind"],
                json.dumps(new),
                apply["cleanup_job_id"],
            ),
        )
    return "written"


def _item_apply(job, url: str, slug: str, extra) -> dict:
    return {
        "source_id": str(job["source_id"]),
        "user_id": job["user_id"],
        "signal_url": url,
        "slug": slug,
        "extra": list(extra or []),
        "cleanup_job_id": str(job["id"]),
    }


# Lines whose next step needs a folder that waits for an answer: the move, and on Gmail
# (the second parameter) the label too.
_NOT_WAITING = "AND NOT (i.category = ANY(%s) AND (%s OR i.label_tries_left = 0))"


def _held(ms, job, adapter, client) -> tuple[list[str], bool]:
    """The parameters of ``_NOT_WAITING``. Not held: questions open for 7 days, whose
    lines go through once more and end as not changed."""
    user_id, source_id = job["user_id"], str(job["source_id"])
    waiting = email_folders.waiting_slugs(ms, user_id, source_id)
    waiting -= email_folders.waiting_slugs(ms, user_id, source_id, expired=True)
    return sorted(waiting), bool(waiting) and adapter.labels_need_folders(client)


def _take_a_try_off_the_rest(
    ms, job, tried: list[str], label_cats: set, held: tuple[list[str], bool]
) -> int:
    """Count a failed try against every waiting mail this check did not get to. Returns how
    many mails that newly leaves without their label or move."""
    rest = (
        "i.job_id = %s AND i.signal_url <> ALL(%s) "
        f"AND (i.label_tries_left > 0 OR i.move_tries_left > 0) {_NOT_WAITING}"
    )
    params = (job["id"], tried, *held)
    rows = ms.fetch_all(
        "SELECT i.signal_url AS url, i.category, i.extra_labels, i.label_tries_left, "
        f"i.move_tries_left FROM email_cleanup_item i WHERE {rest}",
        params,
    )
    lost = 0
    for r in rows:
        if r["label_tries_left"] > 0:
            lost += r["label_tries_left"] == 1
        elif r["move_tries_left"] == 1:
            # A mail counts once: not again when its label was lost before.
            apply = _item_apply(job, r["url"], r["category"], r["extra_labels"])
            lost += r["category"] not in label_cats or _has_label(
                ms, _active_label(ms, r["url"], job["user_id"]), apply
            )
    # The next operation of each: its label while that is pending, else its move.
    ms.execute(
        "UPDATE email_cleanup_item i SET "
        "label_tries_left = GREATEST(label_tries_left - 1, 0), "
        "move_tries_left = move_tries_left - (label_tries_left = 0)::int "
        f"WHERE {rest}",
        params,
    )
    return lost


def _still_proposed(ms, job, row: dict) -> bool:
    """Whether the line is as it was read: a mail the user moves meanwhile leaves the job."""
    now = ms.fetch_one(
        "SELECT category, extra_labels FROM email_cleanup_item "
        "WHERE job_id = %s AND signal_url = %s",
        (job["id"], row["url"]),
    )
    return now is not None and (now["category"], now["extra_labels"]) == (
        row["category"],
        row["extra_labels"],
    )


def _run_window_execute(ms, source, job) -> dict:
    approved = job["approved_actions"]
    if isinstance(approved, str):
        approved = json.loads(approved)
    label_cats = {a["category"] for a in approved or [] if a.get("label")}
    pending = (
        "FROM email_cleanup_item i "
        "LEFT JOIN signals s ON s.url = i.signal_url AND s.user_id = %s AND s.scope = 'personal' "
        "WHERE i.job_id = %s AND (i.label_tries_left > 0 OR i.move_tries_left > 0)"
    )
    params = (source.user_id, job["id"])
    if ms.fetch_one(f"SELECT 1 {pending} LIMIT 1", params) is None:
        _set_state(ms, job, "done")
        return {"state": "done"}
    from services import email_taxonomy

    enabled = email_taxonomy.enabled_slugs(source.user_id)
    # Nothing is counted as a try when no session can be opened.
    adapter = eo._adapter_for(str(source.id), source.user_id)
    client = adapter.organize_session()
    labeled = executed = not_changed = 0
    failed_in_a_row = 0
    achieved = False  # did any label or move succeed, or turn out to be in place?
    tried = []
    try:
        expired = email_folders.waiting_slugs(ms, source.user_id, str(source.id), expired=True)
        rows = ms.fetch_all(
            "SELECT i.signal_url AS url, i.category, i.extra_labels, i.label_tries_left, "
            f"i.move_tries_left, s.sender_hidden {pending} {_NOT_WAITING} "
            # Random, so that three mails that always fail can't end it for the rest.
            "ORDER BY random() LIMIT %s",
            (*params, *_held(ms, job, adapter, client), _TICK_LIMIT),
        )
        for r in rows:
            url, cat = r["url"], r["category"]
            label_left, move_left = r["label_tries_left"], r["move_tries_left"]
            lost = False  # did this mail's label or move end without success?
            tried.append(url)
            if not _still_proposed(ms, job, r):
                continue
            usable = cat in enabled and not r["sender_hidden"]
            label = eo._label_for(source.user_id, cat) if usable else None
            if label:
                try:
                    label = eo._sanitize_artifact_name(label)
                except eo.PermanentActionError:
                    label = None
            if not label:  # hidden, switched off or deleted since, or a name no server takes
                label_left = move_left = 0
                lost = True
            # Approved by an earlier version: People stay in the inbox.
            if email_taxonomy.category_of(source.user_id, cat) == eo._PEOPLE:
                move_left = 0
            apply = _item_apply(job, url, cat, r["extra_labels"])
            if label_left > 0:
                outcome = _label_one(ms, adapter, client, apply)
                if outcome == "waiting" and cat in expired:  # 7 days without an answer: no
                    outcome = "refused"
                if outcome == "waiting":
                    pass  # no try is counted while the question is open
                elif outcome == "failed":
                    label_left -= 1
                    failed_in_a_row += 1
                    lost = label_left == 0
                else:
                    label_left = 0
                    failed_in_a_row = 0
                    achieved = achieved or outcome != "refused"
                    labeled += outcome == "written"
                    lost = outcome == "refused"
            # The move waits for the label, which is set while the mail is in the inbox.
            if (
                label_left == 0
                and move_left > 0
                and failed_in_a_row < 3
                and _still_proposed(ms, job, r)
            ):
                outcome = eo._safe_apply(adapter, client=client, op=eo._MOVE, **apply)
                if outcome == "waiting" and cat in expired:
                    outcome = "refused"
                if outcome == "waiting":
                    pass
                elif outcome == "failed":
                    move_left -= 1
                    failed_in_a_row += 1
                else:
                    move_left = 0
                    failed_in_a_row = 0
                    achieved = achieved or outcome != "refused"
                    executed += outcome == "written"
                if outcome == "refused" or (outcome == "failed" and move_left == 0):
                    # A mail counts once: not again when its label was lost before.
                    lost = lost or not (
                        cat in label_cats
                        and not _has_label(ms, _active_label(ms, url, source.user_id), apply)
                        and r["label_tries_left"] == 0
                    )
            not_changed += lost
            ms.execute(
                "UPDATE email_cleanup_item SET label_tries_left = %s, move_tries_left = %s "
                "WHERE job_id = %s AND signal_url = %s",
                (label_left, move_left, job["id"], url),
            )
            # A dropped connection must not use up the tries of the whole batch.
            if failed_in_a_row >= 3:
                break
        # Nothing but failures: the trouble is not one mail, so the waiting ones pay too.
        if failed_in_a_row >= 3 and not achieved:
            held = _held(ms, job, adapter, client)
            not_changed += _take_a_try_off_the_rest(ms, job, tried, label_cats, held)
    finally:
        adapter.close_session(client)
        ms.execute(
            "UPDATE email_cleanup_job SET labeled = labeled + %s, executed = executed + %s, "
            "not_changed = not_changed + %s, updated_at = NOW() WHERE id = %s",
            (labeled, executed, not_changed, job["id"]),
        )
    if ms.fetch_one(f"SELECT 1 {pending} LIMIT 1", params) is None:
        _set_state(ms, job, "done")
    return {"labeled": labeled, "executed": executed}


def _run_spam_walk(ms, source, job) -> dict:
    after = int(job["backfill_cursor"] or 0)
    max_uid = int(job["backfill_max_uid"] or 0)
    if max_uid <= 0:
        _set_state(ms, job, "done")
        return {"state": "done"}
    adapter = eo._adapter_for(str(source.id), source.user_id)
    client = adapter.organize_session()
    try:
        folder, uidvalidity, uids, _advance, empty = adapter.enumerate_role_folder(
            client, role="junk", after_uid=after, max_uid=max_uid
        )
        if folder is None:
            _set_state(ms, job, "done")
            return {"state": "done"}
        if job["backfill_uidvalidity"] and uidvalidity != int(job["backfill_uidvalidity"]):
            uv, un = adapter.folder_uidnext(client, folder)
            ms.execute(
                "UPDATE email_cleanup_job SET backfill_cursor = 0, backfill_max_uid = %s, "
                "backfill_uidvalidity = %s, updated_at = NOW() WHERE id = %s",
                (max(un - 1, 0), uv, job["id"]),
            )
            return {}
        if empty:
            _set_state(ms, job, "done")
            return {"state": "done"}
        return _move_spam(ms, source, job, adapter, client, folder, uidvalidity, uids)
    finally:
        adapter.close_session(client)


def _move_spam(ms, source, job, adapter, client, folder: str, uidvalidity: int, uids) -> dict:
    """Move one slice of the spam folder to Trash. A mail that can never move is passed
    over, one that fails is tried ``_TRIES`` times. A failed mail has a ``failed`` item row
    with its tries left; the position stays before it until none are left."""
    safe = int(job["backfill_cursor"] or 0)
    scanned = executed = not_changed = 0
    given_up = ms.fetch_one(
        "SELECT COUNT(*) AS n FROM email_cleanup_item "
        "WHERE job_id = %s AND reason = 'failed' AND move_tries_left = 0",
        (job["id"],),
    )["n"]
    left_behind = None  # how many mails the folder still holds, once the job gives up
    try:
        for uid in uids:
            surl = _synthetic_url(str(source.id), uidvalidity, uid)
            outcome = eo._safe_apply(
                adapter,
                source_id=str(source.id),
                user_id=source.user_id,
                signal_url=surl,
                op=eo._TRASH,
                slug="",
                mailbox=folder,
                cleanup_job_id=str(job["id"]),
                client=client,
            )
            if outcome == "written":
                executed += 1
                ms.execute(
                    "INSERT INTO email_cleanup_item (job_id, signal_url, category) "
                    "VALUES (%s, %s, '__spam__') ON CONFLICT (job_id, signal_url) "
                    "DO UPDATE SET reason = '', move_tries_left = 0",
                    (job["id"], surl),
                )
                if given_up:  # something moves again: those before don't count any more
                    ms.execute(
                        "UPDATE email_cleanup_item SET reason = '' "
                        "WHERE job_id = %s AND reason = 'failed' AND move_tries_left = 0",
                        (job["id"],),
                    )
                    given_up = 0
            elif outcome in ("skipped", "refused"):  # it stays where it is, for good
                not_changed += 1
            else:
                tries_left = ms.fetch_one(
                    "INSERT INTO email_cleanup_item AS i "
                    "(job_id, signal_url, category, reason, move_tries_left) "
                    "VALUES (%s, %s, '__spam__', 'failed', %s) "
                    "ON CONFLICT (job_id, signal_url) DO UPDATE SET reason = 'failed', "
                    "move_tries_left = GREATEST(i.move_tries_left - 1, 0) "
                    "RETURNING move_tries_left",
                    (job["id"], surl, _TRIES - 1),
                )["move_tries_left"]
                if tries_left:
                    break  # the next check tries this mail again
                not_changed += 1
                given_up += 1
            scanned += 1
            safe = uid
            if given_up >= _SPAM_GIVE_UP:
                break
        if given_up >= _SPAM_GIVE_UP:
            try:
                left_behind = _folder_count(client, folder)
            except Exception as exc:  # noqa: BLE001 - the count so far stands
                _log.warning("email_cleanup_spam_count_failed type=%s", type(exc).__name__)
    finally:
        # What was done is kept, also when the connection drops.
        ms.execute(
            "UPDATE email_cleanup_job SET backfill_cursor = %s, backfill_uidvalidity = %s, "
            "scanned = scanned + %s, executed = executed + %s, "
            "not_changed = COALESCE(%s, not_changed + %s), updated_at = NOW() WHERE id = %s",
            (safe, uidvalidity, scanned, executed, left_behind, not_changed, job["id"]),
        )
    if given_up >= _SPAM_GIVE_UP:
        _set_state(ms, job, "done")
    return {"trashed": executed}


def _restore_categories(ms, job) -> None:
    """Put Lumogis's own category back for mail with nothing left in place after an undo."""
    approved = job.get("approved_actions")
    if isinstance(approved, str):
        approved = json.loads(approved)
    if not approved:
        return
    from services import email_taxonomy

    enabled = list(email_taxonomy.enabled_slugs(job["user_id"]))
    # SCOPE-EXEMPT: the owner's rows for mail of their own job, household copy included.
    ms.execute(
        "UPDATE signals s SET category = i.previous_category, extra_labels = ARRAY("
        "SELECT x FROM unnest(i.previous_extra_labels) x WHERE x = ANY(%s)) "
        "FROM email_cleanup_item i "
        "WHERE i.job_id = %s AND i.signal_url = s.url AND s.user_id = %s "
        "AND i.category = ANY(%s) AND s.category = i.category AND i.previous_category = ANY(%s) "
        "AND NOT s.sorted_by_user "
        "AND NOT EXISTS (SELECT 1 FROM email_organize_log l "
        "WHERE l.signal_url = i.signal_url AND l.cleanup_job_id = i.job_id "
        "AND l.reversed_at IS NULL)",
        (
            enabled,
            job["id"],
            job["user_id"],
            [a["category"] for a in approved],
            enabled,
        ),
    )


def _run_undo(ms, source, job) -> dict:
    ops = list(job["undo_ops"] or [eo._LABEL, eo._MOVE, eo._TRASH])
    pages = math.ceil(_unreversed(ms, job["id"], ops) / _TICK_LIMIT)
    if not pages:
        _restore_categories(ms, job)
        _set_state(ms, job, "done")
        ms.execute("UPDATE email_cleanup_job SET undo_ops = NULL WHERE id = %s", (job["id"],))
        return {"state": "done"}
    # undo_ticks only rises on a check that put nothing back, so such a page is not read
    # again straight away; wrapping round retries temporary failures.
    offset = (int(job["undo_ticks"] or 0) % pages) * _TICK_LIMIT
    rows = (
        ms.fetch_all(
            "SELECT id, signal_url, op, reverse_token FROM email_organize_log "
            "WHERE cleanup_job_id = %s AND reversed_at IS NULL AND op = ANY(%s) "
            "ORDER BY (op = 'move' OR op = 'trash') DESC, id ASC LIMIT %s OFFSET %s",
            (str(job["id"]), ops, _TICK_LIMIT, offset),
        )
        or []
    )
    adapter = eo._adapter_for(str(source.id), source.user_id)
    client = adapter.organize_session()
    reversed_n = 0
    retry = False  # did anything fail that a later try could still fix?
    try:
        for r in rows:
            try:
                eo.put_back(ms, adapter, client, {**r, "user_id": source.user_id})
                reversed_n += 1
            except Exception as exc:  # noqa: BLE001 - counted, row stays active
                retry = retry or not isinstance(exc, eo.PermanentActionError)
                _log.warning(
                    "email_cleanup_reverse_failed url=%s type=%s",
                    r["signal_url"],
                    type(exc).__name__,
                )
    finally:
        adapter.close_session(client)
    remaining = ms.fetch_one(
        "SELECT 1 FROM email_organize_log WHERE cleanup_job_id = %s AND reversed_at IS NULL "
        "AND op = ANY(%s) LIMIT 1",
        (str(job["id"]), ops),
    )
    # Only a sweep that got nothing done counts towards the bound, so a big undo that
    # is still moving is not cut off.
    ticks = int(job["undo_ticks"] or 0) + (0 if reversed_n else 1)
    # Every row was tried, nothing moved, and the rest can never be put back (the mail was
    # deleted or moved by hand), so waiting would only block the next clean-up.
    hopeless = not reversed_n and not retry and pages == 1
    if remaining is None or hopeless or ticks >= _UNDO_MAX_TICKS:
        _restore_categories(ms, job)
    if remaining is None:
        ms.execute(
            "UPDATE email_cleanup_job SET reversed = reversed + %s, undo_ops = NULL, "
            "state = 'done', updated_at = NOW() WHERE id = %s",
            (reversed_n, job["id"]),
        )
    elif hopeless or ticks >= max(_UNDO_MAX_TICKS, pages):  # every page gets a try
        # Give up on irreversible rows so the job stops blocking new jobs.
        ms.execute(
            "UPDATE email_cleanup_job SET reversed = reversed + %s, undo_ops = NULL, "
            "state = 'failed', undo_ticks = %s, updated_at = NOW() WHERE id = %s",
            (reversed_n, ticks, job["id"]),
        )
    else:
        ms.execute(
            "UPDATE email_cleanup_job SET reversed = reversed + %s, undo_ticks = %s, "
            "updated_at = NOW() WHERE id = %s",
            (reversed_n, ticks, job["id"]),
        )
    return {"reversed": reversed_n}
