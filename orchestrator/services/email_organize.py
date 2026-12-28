# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-645 — systematic, opt-in mailbox organization (label / folder-sort) + reversal.

Applies Lumogis's internal email ``category`` classification as visible organization
in the user's real mailbox, under two independent per-mailbox opt-ins (default off,
reversible). Reuses the LUM-623 mechanical write layer (``EmailImapSource.apply_organize``
/ ``reverse_writeback``) directly — this is systematic-post-consent, not the per-action
Ask/Do producer. Every write is recorded in the ``email_organize_log`` ledger, which is:
idempotency (a per-op LEFT JOIN excludes done work, includes stragglers), bulk reversal,
and the visible activity log.

Keyed on the signal **url** (``imap://{source_id}/{uidvalidity}/{uid}``) — the email
identity from which ``apply_organize`` parses ``(uidvalidity, uid)``.

Entry points, all run by the mail check, one after the other:
  * ``reconcile_tick``   — a bounded STANDING sweep that files new mail and, after it, what is
    still waiting. Nothing else files mail: a second writer would move it twice.
  * ``undo_tick``        — a bounded reversal sweep when ``organize_undo_scope`` is set.
  * ``rehome_tick``      — moves mail out of the old ``Lumogis/`` folders, once asked.

What is filed without asking is stored per mailbox as lists of slugs; ``admin/*`` means
a category with everything in it. Updates and Offers are moved at once, everything else
when it is marked Done, and People never.
"""

from __future__ import annotations

import json
import logging
import math
import time
from datetime import datetime
from datetime import timezone
from typing import NamedTuple

from actions.errors import PermanentActionError

import config
from services import email_folders
from services import email_taxonomy

_log = logging.getLogger(__name__)

try:  # Prefer a typed unique-violation catch; degrade to never-matching if absent.
    from psycopg2.errors import UniqueViolation as _UniqueViolation
except Exception:  # pragma: no cover - psycopg2 is always present in the product image

    class _UniqueViolation(Exception):  # type: ignore[no-redef]
        """Placeholder so the narrow catch below is still syntactically valid."""


_TICK_LIMIT = 200
# LUM-729 follow-up (FP-076). Same number and the same reason as
# `email_cleanup._UNDO_MAX_TICKS`: bound the undoing state so one message that
# cannot be reversed cannot wedge it. Here the consequence of NOT bounding it is
# worse — `feed_monitor._run_organize_tick` skips the reconcile sweep whenever an
# undo reports work, so a permanently-failing row disables organize for that
# mailbox outright, silently, while re-opening an IMAP session every tick forever.
_UNDO_MAX_TICKS = 20
# op -> forward label/move/trash
_LABEL = "label"
_MOVE = "move"
_TRASH = "trash"  # LUM-646: move to the provider \Trash special-use folder (cleanup only)
# What filing says when the number of a mail no longer leads to it.
_NUMBER_GONE = ("no_message_id", "stale")
FILED_AT_ONCE = frozenset({"updates", "promotional_bulk"})  # the rest waits for Done
_PEOPLE = "family_personal"  # never moved
_EVERY = "/*"  # "admin/*": the category and whatever is in it, also labels added later
# The folders of earlier versions, after an optional INBOX prefix (a Postgres regex).
_OLD_FOLDER = r"^(INBOX[./])?Lumogis[./]"
# Per-source opt-in cache: source_id -> (_OptIn, expiry).
# A short TTL bounds cross-process staleness: invalidate_opt_in_cache only clears the
# worker that served a PATCH, but the feed poller is a separate process — the TTL lets
# its cache self-heal within a few seconds of an opt-in/undo change (LUM-645 review).
_opt_in_cache: dict[str, tuple] = {}
_OPT_IN_TTL_SECONDS = 20.0


class _OptIn(NamedTuple):
    label_on: bool
    folder_on: bool
    folder_slugs: frozenset
    since: object
    label_slugs: frozenset | None = None  # None = every category is labelled
    category_since: dict = {}  # {"label"|"move": {slug: time}}


def invalidate_opt_in_cache(source_id: str) -> None:
    _opt_in_cache.pop(str(source_id), None)


def _sanitize_artifact_name(label: str) -> str:
    """Reject control chars (CR/LF/NUL and other C0) and cap length before a
    user-editable taxonomy label is used as a mailbox artifact name."""
    if not label:
        raise PermanentActionError("bad_label", "empty category label")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in label):
        raise PermanentActionError("bad_label", "control character in category label")
    return label[:64]


def _json(value, default):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return default
    return default if value is None else value


def _slugs(value) -> frozenset:
    return frozenset(str(c) for c in _json(value, []) if c)


def _opt_in_for(source_id: str, *, bypass_cache: bool = False) -> _OptIn:
    key = str(source_id)
    if not bypass_cache:
        hit = _opt_in_cache.get(key)
        if hit is not None and hit[1] > time.monotonic():
            return hit[0]
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: keyed on the source PK (owner-scoped), not a household read.
    row = ms.fetch_one(
        "SELECT organize_label_enabled, organize_folder_enabled, "
        "organize_folder_categories, organize_since, "
        "organize_label_categories, organize_category_since "
        "FROM sources WHERE id::text = %s",
        (str(source_id),),
    )
    if not row:
        built = _OptIn(False, False, frozenset(), None)
    else:
        labels = row.get("organize_label_categories")
        built = _OptIn(
            bool(row.get("organize_label_enabled")),
            bool(row.get("organize_folder_enabled")),
            _slugs(row.get("organize_folder_categories")) - {"other"},
            row.get("organize_since"),
            None if labels is None else _slugs(labels),
            _json(row.get("organize_category_since"), {}),
        )
    _opt_in_cache[key] = (built, time.monotonic() + _OPT_IN_TTL_SECONDS)
    return built


def remember(source_id: str, label_cats: list[str], move_cats: list[str]) -> None:
    """Sort new mail the way a clean-up was just approved: add its choices to the
    mailbox's standing ones. Runs inside the caller's transaction; the caller clears
    the opt-in cache after the commit."""
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: keyed on the source PK (owner-scoped), not a household read.
    row = ms.fetch_one(
        "SELECT organize_label_enabled, organize_folder_enabled, organize_label_categories, "
        "organize_folder_categories, organize_category_since, NOW() AS now "
        "FROM sources WHERE id::text = %s FOR UPDATE",
        (str(source_id),),
    )
    since = _json(row["organize_category_since"], {})
    now = row["now"].isoformat()

    def merged(op: str, switch: str, column: str, chosen: list[str]):
        on, stored = bool(row[switch]), row[column]
        if not chosen or (on and stored is None and op == "label"):  # NULL = every category
            return on, stored
        current = _slugs(stored) if on else frozenset()  # a switched-off list counts as empty
        since.setdefault(op, {}).update({slug: now for slug in set(chosen) - current})
        return True, sorted(current | set(chosen))

    label_on, labels = merged(
        "label", "organize_label_enabled", "organize_label_categories", label_cats
    )
    folder_on, folders = merged(
        "move", "organize_folder_enabled", "organize_folder_categories", move_cats
    )
    ms.execute(
        "UPDATE sources SET organize_label_enabled = %s, organize_folder_enabled = %s, "
        "organize_label_categories = %s::jsonb, organize_folder_categories = %s::jsonb, "
        "organize_category_since = %s::jsonb, "
        "organize_since = COALESCE(organize_since, NOW()) WHERE id::text = %s",
        (
            label_on,
            folder_on,
            None if labels is None else json.dumps(_json(labels, [])),
            None if folders is None else json.dumps(_json(folders, [])),
            json.dumps(since),
            str(source_id),
        ),
    )


def choice_starts(owned: dict, *, label_on: bool, labels: list | None, folders: list[str]) -> dict:
    """``organize_category_since`` for newly saved choices: a new one starts now, so that
    an older "apply to existing mail" does not reach into it. ``owned`` holds the stored
    switches and lists; the key ``*`` stands for "every category is labelled"."""
    since = _json(owned.get("organize_category_since"), {})
    now = datetime.now(timezone.utc).isoformat()

    def stored(switch: str, column: str) -> list | None:
        return _json(owned.get(column), None) if owned.get(switch) else []

    before = stored("label_on", "label_choices")
    was_on = bool(owned.get("label_on"))
    old = since.get("label", {})
    if not label_on:
        since.pop("label", None)
    elif labels is None:
        if not was_on or before is not None:
            since["label"] = {**old, "*": now}
    else:
        all_before = was_on and before is None
        new = {}
        for slug in labels:
            if slug in old:
                new[slug] = old[slug]
            elif all_before and "*" in old:
                new[slug] = old["*"]
            elif not all_before and slug not in (before or []):
                new[slug] = now
        since["label"] = new
    before = stored("folder_on", "folder_choices") or []
    old = since.get("move", {})
    since["move"] = {s: old[s] for s in folders if s in old and s in before}
    since["move"].update({s: now for s in folders if s not in before})
    return since


def _covered(user_id: str, chosen) -> dict[str, list[str]]:
    """``{slug: [the choices that cover it]}``."""
    covered: dict[str, list[str]] = {}
    for choice in chosen:
        slugs = [choice.removesuffix(_EVERY)]
        if choice.endswith(_EVERY):
            category = slugs[0]
            slugs += [
                c["slug"] for c in email_taxonomy.load_taxonomy(user_id) if c["parent"] == category
            ]
        for slug in slugs:
            covered.setdefault(slug, []).append(choice)
    return covered


def _movable(user_id: str, chosen) -> dict[str, list[str]]:
    """:func:`_covered` without People and what is in it, which are never moved."""
    return {
        slug: choices
        for slug, choices in _covered(user_id, chosen).items()
        if email_taxonomy.category_of(user_id, slug) != _PEOPLE
    }


def _starts(covered: dict[str, list[str]], since: dict | None) -> dict[str, str]:
    """The earliest start of the choices covering each slug. A choice without one of its
    own started with the mailbox, so the slug gets none either."""
    since = since or {}
    return {
        slug: min((since[c] for c in choices), key=datetime.fromisoformat)
        for slug, choices in covered.items()
        if all(c in since for c in choices)
    }


def _label_for(user_id: str, slug: str) -> str | None:
    return email_taxonomy.label_map(user_id).get(slug)


def _has_active_row(ms, signal_url: str, op: str) -> bool:
    row = ms.fetch_one(
        "SELECT 1 FROM email_organize_log "
        "WHERE signal_url = %s AND op = %s AND reversed_at IS NULL LIMIT 1",
        (signal_url, op),
    )
    return row is not None


def label_pairs(
    ms, adapter, client, source_id: str, user_id: str, slug: str, extra: list[str] | None
) -> list[tuple[str, str]] | None:
    """``(slug, folder)`` of the labels a mail of ``slug`` gets, the folder empty where a
    label is a keyword; None while the folder of ``slug`` waits for the user's answer."""
    if not _label_for(user_id, slug):
        raise PermanentActionError("bad_label", "no such category or label")
    gmail = adapter.labels_need_folders(client)
    pairs = []
    for s in [slug, *_further(user_id, slug, extra)]:
        path = ""
        if gmail:
            path = email_folders.folder_for(ms, adapter, client, source_id, user_id, s)
        if path is not None:
            pairs.append((s, path))
        elif s == slug:  # a further label whose folder waits is only left off
            return None
    return pairs


def swap_labels(adapter, client, folder: str, message_id: str, ours: list, pairs: list) -> dict:
    """Replace Lumogis's labels ``ours`` by those of ``pairs`` on a mail in ``folder``; the
    label part of the new undo token."""
    put = adapter.set_labels(client, folder=folder, message_id=message_id, remove=ours, add=pairs)
    # What was Lumogis's and stays is still Lumogis's.
    kept = [t for t in ours if t in put["targets"] and t not in put["added"] and t != folder]
    return {**put, "added": put["added"] + kept}


def _arrived(ms, adapter, client, user_id: str, signal_url: str, path: str) -> dict | None:
    """The undo token of a move into ``path`` that broke off before its ledger row: the
    mail is there, and no other row stands for it."""
    # SCOPE-EXEMPT: the owner's own row and ledger.
    mail = ms.fetch_one(
        "SELECT s.email_message_id AS mid FROM signals s WHERE s.url = %s AND s.user_id = %s "
        "AND s.scope = 'personal' AND NOT s.sender_hidden AND NOT EXISTS "
        "(SELECT 1 FROM email_organize_log l WHERE l.user_id = s.user_id AND l.op = 'move' "
        "AND l.reversed_at IS NULL AND l.target = %s "
        "AND l.reverse_token->>'message_id' = s.email_message_id)",
        (signal_url, user_id, path),
    )
    if not mail or adapter.count_in(client, path, mail["mid"]) != 1:
        return None
    token = {"op": "move", "mailbox": "INBOX", "message_id": mail["mid"], "target": path}
    if adapter.labels_need_folders(client):
        # A labelled mail that the user archived looks exactly like one that was moved.
        if ms.fetch_one(
            "SELECT 1 FROM email_organize_log WHERE signal_url = %s AND user_id = %s "
            "AND op = 'label' AND reversed_at IS NULL AND reverse_token->'targets' ? %s",
            (signal_url, user_id, path),
        ):
            return None
        token["added"] = [path]
    return token


def _apply_one(
    adapter,
    *,
    source_id: str,
    user_id: str,
    signal_url: str,
    op: str,
    slug: str,
    extra: list[str] | None = None,
    mailbox: str = "INBOX",
    cleanup_job_id: str | None = None,
    step_id: int | None = None,
    path: str | None = None,
    client=None,
) -> bool | None:
    """Apply one organize op and record the ledger row. Returns True on write, None while
    the folder waits for the user's answer. ``extra``: further labels of the mail.
    ``client`` (batch path) reuses one IMAP session across the whole sweep.

    ``mailbox`` is the source folder the op acts on (default INBOX; the LUM-646 spam
    pass passes the provider \\Junk folder). ``cleanup_job_id`` attributes the ledger
    row to a LUM-646 cleanup job (NULL for the standing organize), so a job-scoped
    undo reverses only that job's rows. ``step_id`` is the sorting step the row belongs
    to; without one (and without a job) it is a step of what runs by itself. ``path``
    moves into this folder instead of the category's."""
    from actions.handlers.imap_writeback import _parse_imap_url

    parsed = _parse_imap_url(signal_url)
    if parsed is None:
        return False
    _sid, uidvalidity, uid = parsed
    ms = config.get_metadata_store()
    if _has_active_row(ms, signal_url, op):
        return False  # idempotent (partial-unique index is the backstop)
    further = []
    if op == _LABEL:
        pairs = label_pairs(ms, adapter, client, source_id, user_id, slug, extra)
        if pairs is None:
            return None
        (_, path), *further = pairs
    elif op != _MOVE:
        path = ""
    elif not path:
        path = email_folders.folder_for(ms, adapter, client, source_id, user_id, slug)
        if path is None:
            return None
    try:
        reverse = adapter.apply_organize(
            uidvalidity=uidvalidity,
            uid=uid,
            op=op,
            path=path,
            slug=slug,
            extra=further,
            mailbox=mailbox,
            client=client,
        )
    except PermanentActionError as exc:
        if op != _MOVE or mailbox != "INBOX" or client is None or exc.code not in _NUMBER_GONE:
            raise
        reverse = _arrived(ms, adapter, client, user_id, signal_url, path)
        if reverse is None:
            raise
    if op == _MOVE and mailbox == "INBOX":
        # Filed from the inbox, so it isn't in a folder of the user's.
        # SCOPE-EXEMPT: the owner's own mail and its household copies.
        ms.execute(
            "UPDATE signals SET own_folder = NULL WHERE url = %s AND user_id = %s",
            (signal_url, user_id),
        )
    reverse_token = {"source_id": str(source_id), **reverse}
    if step_id is None and cleanup_job_id is None:
        from services import email_moves

        step_id = email_moves.auto_step(ms, source_id, user_id, slug, signal_url)
    try:
        ms.execute(
            "INSERT INTO email_organize_log "
            "(user_id, source_id, signal_url, op, target, label_kind, reverse_token, "
            " cleanup_job_id, step_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)",
            (
                user_id,
                str(source_id),
                signal_url,
                op,
                reverse.get("target"),
                reverse.get("label_kind"),
                json.dumps(reverse_token),
                cleanup_job_id,
                step_id,
            ),
        )
    except _UniqueViolation:
        # The ONLY benign failure: a concurrent tick won the race on
        # `uq_email_organize_active`, so the row already exists and the work is
        # already recorded.
        _log.info("email.organize.duplicate_row signal_url=%s op=%s", signal_url, op)
        if reverse.get("added"):
            # The other writer may have looked after us and found the labels there already.
            ms.execute(
                "UPDATE email_organize_log SET reverse_token = jsonb_set(reverse_token, "
                "'{added}', (reverse_token->'added') || %s::jsonb) WHERE signal_url = %s "
                "AND op = %s AND reversed_at IS NULL AND reverse_token ? 'added'",
                (json.dumps(reverse["added"]), signal_url, op),
            )
    except Exception:
        # Anything else is NOT benign and must not be silently relabelled as a
        # duplicate. The mailbox write has already been applied at this point, so
        # a missing ledger row means no undo path AND re-application on every
        # subsequent tick, forever. This catch used to be bare, and it hid exactly
        # that: a schema drift (`cleanup_job_id` absent) surfaced for years as
        # `duplicate_row` at INFO. Re-raised so the caller's own error handling
        # sees a real failure.
        _log.exception("email.organize.ledger_write_failed signal_url=%s op=%s", signal_url, op)
        raise
    return True


def _further(user_id: str, slug: str, extra: list[str] | None) -> list[str]:
    enabled = email_taxonomy.enabled_slugs(user_id)
    return [x for x in extra or [] if x in enabled and x not in (slug, "other")]


def _adapter_for(source_id: str, user_id: str):
    from actions.handlers.imap_writeback import _load_owned_source
    from adapters.email_imap_source import EmailImapSource

    return EmailImapSource(_load_owned_source(source_id, user_id))


def _safe_apply(adapter, **kw) -> str:
    """Apply one op, swallowing per-message failures so the batch continues.

    ``"written"``: a ledger row was written. ``"skipped"``: there is nothing to do.
    ``"waiting"``: the folder waits for the user's answer.
    ``"refused"``: it can never work. ``"failed"``: transient, no ledger row, so the
    next reconcile_tick retries it."""
    try:
        written = _apply_one(adapter, **kw)
        if written is None:
            return "waiting"
        return "written" if written else "skipped"
    except PermanentActionError as exc:
        _log.info(
            "email.organize.permanent_skip url=%s op=%s reason=%s",
            kw.get("signal_url"),
            kw.get("op"),
            exc.code,
        )
        return "refused"
    except Exception as exc:  # noqa: BLE001 - transient; no ledger row, retried later
        _log.warning(
            "email.organize.apply_failed url=%s op=%s type=%s",
            kw.get("signal_url"),
            kw.get("op"),
            type(exc).__name__,
        )
    return "failed"


# A message the user had us take back comes back as new mail (an undone move gives it a
# new number), so it is recognised by its Message-ID. A taken-back label stops only
# labelling, a taken-back move both; both parameters are the op about to be done.
# Choosing "apply to existing mail" for that op afterwards (``organize_existing_at``)
# asks for it again. The md5 is what is indexed: a very long Message-ID does not fit a
# btree.
_TAKEN_BACK_SQL = (
    "EXISTS (SELECT 1 FROM email_organize_log t WHERE t.source_id = src.id "
    "AND t.reversed_at IS NOT NULL AND s.email_message_id <> '' "
    "AND (t.op <> 'label' OR %s = 'label') "
    "AND md5(t.reverse_token->>'message_id') = md5(s.email_message_id) "
    "AND t.reverse_token->>'message_id' = s.email_message_id "
    "AND t.reversed_at > COALESCE((src.organize_existing_at->>%s)::timestamptz, '-infinity')"
    "{since_done})"
)

# Mail in a clean-up is the clean-up's to decide: while it is open always, and afterwards
# until "apply to existing mail" is chosen for the op that is the parameter.
_IN_CLEANUP_SQL = (
    "EXISTS (SELECT 1 FROM email_cleanup_item i "
    "JOIN email_cleanup_job j ON j.id = i.job_id "
    "WHERE i.signal_url = s.url AND j.kind = 'window' "
    "AND (j.state IN ('pending', 'backfilling', 'ready', 'executing', 'undoing') "
    "OR (j.updated_at > "
    "COALESCE((src.organize_existing_at->>%s)::timestamptz, '-infinity'){since_done})))"
)

# Marked Done by the mailbox owner, on the mail or on its household copy (the page shows one
# card for both, so the later mark counts), and not before the choice started. Marking it is
# a new decision: an earlier undo or finished clean-up no longer stands in the way.
_DONE_JOIN = (
    "JOIN LATERAL (SELECT st.status, st.updated_at FROM signal_triage st "
    "WHERE st.user_id = s.user_id AND st.signal_id IN (SELECT c.signal_id FROM signals c "
    "WHERE c.signal_id = s.signal_id OR c.published_from = s.signal_id) "
    "ORDER BY st.updated_at DESC LIMIT 1) d ON d.status = 'done' "
    "AND d.updated_at >= COALESCE((%s::jsonb ->> s.category)::timestamptz, %s) "
)


def _pending_for_op(
    ms,
    *,
    source_id: str,
    op: str,
    since,
    limit: int | None,
    categories: list | None = None,
    category_since: dict | None = None,
    exclude: list | None = None,
    urls: list | None = None,
    on_done: bool = False,
) -> list[dict]:
    # signals.source_id is TEXT (= str(sources.id)). Per-op LEFT JOIN: a signal with a
    # label row but no move row is still selected for move. created_at >= organize_since
    # scopes to go-forward by default (apply-to-existing widens `since` to epoch).
    # `categories` (folder-sort) filters IN SQL so out-of-scope mail never fills the LIMIT
    # window — otherwise the oldest non-selected emails would permanently starve the
    # selected ones past the window (LUM-645 review). `exclude` (waiting for a folder) for
    # the same reason.
    # A category added later has its own start (``*``: added by "every category"), so that
    # an older watermark does not pull in mail nobody approved. With ``on_done`` both times
    # compare with when the mail was marked Done, not with when it came.
    # SCOPE-EXEMPT: owner's own source_id + created watermark, not a household read.
    starts = json.dumps(category_since or {})
    params = [op, str(source_id), since]
    if on_done:
        params = [op, starts, since, str(source_id)]
    clause = ""
    if categories is not None:
        clause += " AND s.category = ANY(%s)"
        params.append(list(categories))
    if exclude:
        clause += " AND s.category <> ALL(%s)"
        params.append(list(exclude))
    if urls is not None:
        clause += " AND s.url = ANY(%s)"
        params.append(list(urls))
    if not on_done:
        clause += (
            "  AND s.created_at >= COALESCE((%s::jsonb ->> s.category)::timestamptz, "
            "      (%s::jsonb ->> '*')::timestamptz, s.created_at) "
        )
        params += [starts, starts]
    params += [op, op, op, limit]
    since_done = " AND {} > d.updated_at"
    in_cleanup = _IN_CLEANUP_SQL.format(
        since_done=since_done.format("j.updated_at") if on_done else ""
    )
    taken_back = _TAKEN_BACK_SQL.format(
        since_done=since_done.format("t.reversed_at") if on_done else ""
    )
    return (
        ms.fetch_all(
            "SELECT s.url AS url, s.category AS category, s.extra_labels FROM signals s "
            "JOIN sources src ON src.id::text = s.source_id "
            "LEFT JOIN email_organize_log eol "
            "  ON eol.signal_url = s.url AND eol.op = %s AND eol.reversed_at IS NULL "
            f"{_DONE_JOIN if on_done else ''}"
            "WHERE s.source_id = %s AND s.category <> '' "
            # The user filed it themselves.
            "  AND s.own_folder IS NULL "
            f"{'' if on_done else 'AND s.created_at >= %s '}"
            # Hidden senders' mail is never touched in the mailbox, and sharing an
            # old mail with the household must not get it moved.
            f"  AND eol.id IS NULL AND NOT s.sender_hidden{clause} "
            "  AND s.scope = 'personal' "
            f"  AND NOT {in_cleanup} AND NOT {taken_back} "
            # A step that is still waiting for the mailbox does this mail.
            "  AND NOT EXISTS (SELECT 1 FROM email_sort_step_item si "
            "WHERE si.signal_id = s.signal_id AND si.state = 'open') "
            # New mail first, so that a backlog doesn't hold it up. Random within each, so
            # that mail that has left the inbox by hand can't fill the window for good.
            "ORDER BY (s.created_at > NOW() - INTERVAL '1 day') DESC, random() LIMIT %s",
            tuple(params),
        )
        or []
    )


def reconcile_tick(*, source_id: str, user_id: str, limit: int = _TICK_LIMIT) -> dict:
    """One bounded standing sweep: apply pending label/move ops to classified signals
    lacking an active ledger row (created since the opt-in watermark, or marked Done since
    then). Run every poll tick, so a transiently-failed write is retried here."""
    opt = _opt_in_for(source_id)
    label_on, folder_on, folder_slugs, since = opt[:4]
    result = {"scanned": 0, "labeled": 0, "moved": 0, "skipped": 0, "failed": 0}
    if not (label_on or folder_on) or since is None:
        return result
    ms = config.get_metadata_store()
    # One IMAP session for the whole tick (opened lazily on first pending row) so the
    # sweep does not connect+login+logout per message — a real provider lockout risk.
    state = {"adapter": None, "client": None}

    def _session():
        if state["adapter"] is None:
            state["adapter"] = _adapter_for(source_id, user_id)
            state["client"] = state["adapter"].organize_session()
        return state["adapter"], state["client"]

    def _op(row: dict, op: str) -> str:
        # The user may have moved the mail while the check worked on others.
        if not _unchanged(ms, user_id, row):
            return "moved_meanwhile"
        adapter, client = _session()
        applied = _safe_apply(
            adapter,
            source_id=source_id,
            user_id=user_id,
            signal_url=row["url"],
            op=op,
            slug=row["category"],
            extra=row.get("extra_labels"),
            client=client,
        )
        done = "labeled" if op == _LABEL else "moved"
        result[{"written": done, "waiting": "skipped"}.get(applied, "failed")] += 1
        return applied

    def _sweep(op: str, label_first: dict | None = None, **query) -> None:
        """``label_first``, for a move: the query of the labels. A label that is still due
        is put on before."""
        rows = _pending_for_op(ms, source_id=source_id, op=op, limit=limit, **query)
        due: set[str] = set()
        if label_first and rows:
            urls = [r["url"] for r in rows]
            found = _pending_for_op(
                ms, source_id=source_id, op=_LABEL, limit=None, urls=urls, **label_first
            )
            due = {r["url"] for r in found}
        for row in rows:
            result["scanned"] += 1
            if not _label_for(user_id, row["category"]):
                result["skipped"] += 1
                continue
            # Once moved, the label can't be added any more.
            if row["url"] in due and _op(row, _LABEL) in ("failed", "waiting", "moved_meanwhile"):
                continue
            _op(row, op)

    label_query: dict | None = None
    try:
        if label_on and opt.label_slugs != frozenset():
            covered = None if opt.label_slugs is None else _covered(user_id, opt.label_slugs)
            starts = opt.category_since.get("label")
            waiting = email_folders.waiting_slugs(ms, user_id, source_id)
            if waiting:  # keyword labels need no folder, so only Gmail waits
                adapter, client = _session()
                if not adapter.labels_need_folders(client):
                    waiting = set()
            label_query = {
                "since": since,
                "categories": None if covered is None else list(covered),
                "category_since": starts if covered is None else _starts(covered, starts),
                "exclude": sorted(waiting),
            }
            _sweep(_LABEL, **label_query)
        if folder_on and folder_slugs:
            covered = _movable(user_id, folder_slugs)
            starts = _starts(covered, opt.category_since.get("move"))
            waiting = email_folders.waiting_slugs(ms, user_id, source_id)
            for on_done in (False, True):
                slugs = [
                    s
                    for s in covered
                    if s not in waiting
                    and (email_taxonomy.category_of(user_id, s) not in FILED_AT_ONCE) == on_done
                ]
                # Filter selected categories IN SQL so out-of-scope mail can't starve.
                if slugs:
                    _sweep(
                        _MOVE,
                        since=since,
                        categories=slugs,
                        category_since=starts,
                        label_first=label_query,
                        on_done=on_done,
                    )
    finally:
        if state["client"] is not None:
            state["adapter"].close_session(state["client"])
    return result


def _unchanged(ms, user_id: str, row: dict) -> bool:
    """Whether the mail still has the category and labels it was read with."""
    # SCOPE-EXEMPT: the owner's own personal row.
    now = ms.fetch_one(
        "SELECT category, extra_labels FROM signals WHERE url = %s AND user_id = %s "
        "AND scope = 'personal' AND NOT sender_hidden",
        (row["url"], user_id),
    )
    return now is not None and (now["category"], now["extra_labels"]) == (
        row["category"],
        row.get("extra_labels"),
    )


def old_folder_mails(user_id: str, source_id: str) -> int:
    """How many mails are still in the old ``Lumogis/`` folders and have a new one to go to."""
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        "SELECT s.category, l.target, COUNT(*) AS n FROM email_organize_log l "
        "JOIN signals s ON s.url = l.signal_url AND s.user_id = %s AND s.scope = 'personal' "
        "WHERE l.source_id = %s AND l.op = 'move' AND l.reversed_at IS NULL "
        "AND l.target ~ %s AND s.category <> '' AND NOT s.sender_hidden "
        "GROUP BY s.category, l.target",
        (user_id, str(source_id), _OLD_FOLDER),
    )
    return sum(
        int(r["n"])
        for r in rows or []
        if email_taxonomy.category_of(user_id, r["category"]) != _PEOPLE
        # A folder under Lumogis/ that the user chose is where the mail belongs.
        and r["target"] != email_folders.known_path(ms, source_id, r["category"])
    )


def rehome_tick(*, source_id: str, user_id: str, limit: int = _TICK_LIMIT) -> dict:
    """One bounded step of moving mail from the old ``Lumogis/`` folders to the new ones,
    after the user asked for it. The ledger keeps ``mailbox``, so undo still brings each
    mail back to the inbox."""
    ms = config.get_metadata_store()
    result = {"moved": 0, "failed": 0}
    asked = ms.fetch_one(
        "SELECT organize_rehome_after AS after FROM sources "
        "WHERE id::text = %s AND organize_rehome_after IS NOT NULL "
        "AND organize_undo_scope IS NULL AND NOT EXISTS (SELECT 1 FROM email_cleanup_job j "
        "WHERE j.source_id::text = sources.id::text AND j.state = 'undoing')",
        (str(source_id),),
    )
    if not asked:
        return result
    after = int(asked["after"])
    rows = ms.fetch_all(
        "SELECT l.id, l.signal_url, l.target, l.reverse_token, s.category "
        "FROM email_organize_log l LEFT JOIN signals s "
        "ON s.url = l.signal_url AND s.user_id = %s AND s.scope = 'personal' "
        "AND NOT s.sender_hidden "  # hidden senders' mail is never touched
        "WHERE l.source_id = %s AND l.op = 'move' AND l.reversed_at IS NULL "
        "AND l.id > %s AND l.target ~ %s ORDER BY l.id LIMIT %s",
        (user_id, str(source_id), after, _OLD_FOLDER, limit),
    )
    marker = None  # nothing left to look at: the move is over
    if rows:
        marker = _rehome_rows(ms, source_id, user_id, rows, after, result)
        if len(rows) < limit and marker == rows[-1]["id"]:
            marker = None
    ms.execute(
        "UPDATE sources SET organize_rehome_after = %s "
        "WHERE id::text = %s AND organize_rehome_after = %s",  # not if asked again meanwhile
        (marker, str(source_id), after),
    )
    return result


def _rehome_rows(ms, source_id: str, user_id: str, rows, after: int, result: dict) -> int:
    """Move these rows' mail; returns the id the next check starts after. A mail that can't
    be moved is passed over; three in a row stop the check in front of them."""
    waiting = email_folders.waiting_slugs(ms, user_id, source_id)
    marker, failures, first_failed = after, 0, None
    adapter = _adapter_for(source_id, user_id)
    client = adapter.organize_session()
    try:
        for row in rows:
            slug, moved = row["category"], False
            try:
                if (
                    slug
                    and slug not in waiting
                    and email_taxonomy.category_of(user_id, slug) != _PEOPLE
                ):
                    new = email_folders.folder_for(ms, adapter, client, source_id, user_id, slug)
                    if new is not None and new != row["target"]:
                        _rehome_one(ms, adapter, client, row, new)
                        moved = True
            except Exception as exc:  # noqa: BLE001 - this mail stays counted
                _log.warning(
                    "email.organize.rehome_failed url=%s type=%s",
                    row["signal_url"],
                    type(exc).__name__,
                )
                result["failed"] += 1
                failures += 1
                first_failed = first_failed or row["id"]
                if failures == 3:
                    break
                continue
            if moved:
                result["moved"] += 1
                failures, marker = 0, row["id"]
            elif not failures:  # nothing to do for this one
                marker = row["id"]
        else:
            marker = rows[-1]["id"]
    finally:
        adapter.close_session(client)
    # Nothing worked: step over the first, so that one bad mail can't hold the rest.
    if failures == 3 and not result["moved"]:
        marker = first_failed
    return marker


def _rehome_one(ms, adapter, client, row: dict, new: str) -> None:
    old, token = row["target"], _json(row["reverse_token"], {})
    added = adapter.move_by_message_id(client, token.get("message_id"), old, new)
    token = {**token, "target": new}
    token.pop("added", None)
    if added is not None:
        token["added"] = added
    if added is None:  # keyword labels aren't folders
        _retarget(ms, row["id"], token)
        return
    label = ms.fetch_one(
        "SELECT id, reverse_token FROM email_organize_log "
        "WHERE signal_url = %s AND op = 'label' AND reversed_at IS NULL AND target = %s",
        (row["signal_url"], old),
    )
    if label is not None:
        labels = _json(label["reverse_token"], {})
        # Lumogis had put the new folder's label on: moving back takes it off again.
        if new in labels.get("added", []):
            token["added"] = [new]
    _retarget(ms, row["id"], token)
    if label is None:
        return
    before = labels.get("added", [old])
    targets = [new if t == old else t for t in labels.get("targets", [old])]
    labels["targets"] = list(dict.fromkeys(targets))
    # The folder's own label is the move's, not the label row's.
    labels["added"] = [t for t in before if t not in (old, new)]
    _retarget(ms, label["id"], {**labels, "target": new})


def rekey(ms, user_id: str, old_url: str, new_url: str) -> None:
    """The mail has a new number in the mailbox: it keeps its entry under the new
    address. Nothing happens if that address is already known."""
    if old_url == new_url:
        return
    with ms.transaction():
        # SCOPE-EXEMPT: the owner's own rows of this one mail, household copy included.
        if ms.fetch_one(
            "SELECT 1 FROM signals WHERE url = %s AND user_id = %s LIMIT 1", (new_url, user_id)
        ):
            return
        ms.execute(
            "UPDATE signals SET url = %s WHERE url = %s AND user_id = %s",
            (new_url, old_url, user_id),
        )
        ms.execute(
            "UPDATE email_organize_log SET signal_url = %s WHERE signal_url = %s AND user_id = %s",
            (new_url, old_url, user_id),
        )
        ms.execute(
            "UPDATE email_cleanup_item i SET signal_url = %s WHERE i.signal_url = %s "
            "AND NOT EXISTS (SELECT 1 FROM email_cleanup_item o "
            "WHERE o.job_id = i.job_id AND o.signal_url = %s)",
            (new_url, old_url, new_url),
        )


def put_back(ms, adapter, client, row: dict) -> None:
    """Take back what one ledger row did (``id, signal_url, user_id, reverse_token``)."""
    from actions.handlers.imap_writeback import _parse_imap_url

    token = _json(row["reverse_token"], {})
    place = adapter.reverse_writeback(
        op=token.get("op"),
        mailbox=token.get("mailbox", "INBOX"),
        message_id=token.get("message_id"),
        target=token.get("target"),
        flag=token.get("flag"),
        added=token.get("added"),
        client=client,
    )
    ms.execute("UPDATE email_organize_log SET reversed_at = NOW() WHERE id = %s", (row["id"],))
    parsed = _parse_imap_url(row["signal_url"])
    if parsed and isinstance(place, tuple) and token.get("mailbox", "INBOX") == "INBOX":
        rekey(ms, row["user_id"], row["signal_url"], f"imap://{parsed[0]}/{place[0]}/{place[1]}")


def came_back(
    ms, adapter, source_id: str, user_id: str, url: str, message_id: str, sender: str
) -> bool:
    """Whether the mail now at ``url`` is one that left the inbox and already has an entry:
    Lumogis moved it, or the user filed it in their own mail app. Then the entry follows
    it. A second copy of a mail that is still where it was is not. Raises if the mailbox
    can't be asked."""
    if not message_id:
        return False
    # Hidden or not, it is the same mail.
    # SCOPE-EXEMPT: the owner's own personal rows and ledger.
    rows = ms.fetch_all(
        "SELECT l.id, l.target, s.url AS signal_url, l.reversed_at, s.own_folder "
        "FROM signals s LEFT JOIN email_organize_log l ON l.signal_url = s.url "
        "AND l.user_id = s.user_id AND l.op IN ('move', 'trash') "
        "WHERE s.user_id = %s AND s.source_id = %s AND s.scope = 'personal' "
        "AND s.email_message_id = %s AND s.from_addr = %s AND s.url <> %s "
        "AND (l.id IS NOT NULL OR s.own_folder IS NOT NULL) "
        "ORDER BY (l.id IS NOT NULL AND l.reversed_at IS NULL) DESC, l.id DESC NULLS LAST",
        (user_id, str(source_id), message_id, sender, url),
    )
    seen: set[str] = set()
    for row in rows or []:
        old = row["signal_url"]
        if old in seen:
            continue
        seen.add(old)
        if _gone(adapter, row, message_id):
            _follow(ms, user_id, row, url, str(source_id), message_id)
            return True
    return False


def _gone(adapter, row: dict, message_id: str) -> bool:
    """Whether the mail is no longer where it was."""
    from actions.handlers.imap_writeback import _parse_imap_url

    active = row["id"] is not None and row["reversed_at"] is None
    folder = row["target"] if active else row["own_folder"]
    if folder:
        return not adapter.holds(folder, message_id)
    parsed = _parse_imap_url(row["signal_url"])
    return bool(parsed) and parsed[2] not in adapter.uids_in_inbox(parsed[1], [parsed[2]])


def _follow(ms, user_id: str, row: dict, url: str, source_id: str, message_id: str) -> None:
    """The mail of this entry is in the inbox again, at ``url``."""
    rekey(ms, user_id, row["signal_url"], url)
    if row["id"] is not None and row["reversed_at"] is None:
        # The user took it out of the folder: it is not filed again.
        ms.execute("UPDATE email_organize_log SET reversed_at = NOW() WHERE id = %s", (row["id"],))
    if row["own_folder"] is None:
        return
    if row["id"] is None or row["reversed_at"] is not None:
        # Filed by the user, so there is no row to take back. One taken back already tells
        # the sweep the same (_TAKEN_BACK_SQL). "by_user": not shown in the organise log.
        token = {
            "source_id": source_id,
            "op": _MOVE,
            "mailbox": "INBOX",
            "message_id": message_id,
            "target": row["own_folder"],
            "by_user": True,
        }
        ms.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
            "reverse_token, reversed_at) VALUES (%s, %s, %s, 'move', %s, %s::jsonb, NOW())",
            (user_id, source_id, url, row["own_folder"], json.dumps(token)),
        )
    # SCOPE-EXEMPT: the owner's own mail and its household copies.
    ms.execute(
        "UPDATE signals SET own_folder = NULL WHERE url = %s AND user_id = %s", (url, user_id)
    )
    # Its labels are taken off where it is now.
    ms.execute(
        "UPDATE email_organize_log SET reverse_token = "
        "jsonb_set(reverse_token, '{mailbox}', '\"INBOX\"'::jsonb) "
        "WHERE signal_url = %s AND user_id = %s AND op = 'label' AND reversed_at IS NULL",
        (url, user_id),
    )


def _retarget(ms, row_id: int, token: dict) -> None:
    ms.execute(
        "UPDATE email_organize_log SET target = %s, reverse_token = %s::jsonb WHERE id = %s",
        (token["target"], json.dumps(token), row_id),
    )


def undo_tick(*, source_id: str, user_id: str, limit: int = _TICK_LIMIT) -> dict:
    """One bounded reversal sweep when organize_undo_scope is set. Reverses move rows
    before label rows per signal_url (a label reverse searches the original mailbox by
    Message-ID, which fails if the message was moved out of INBOX first). Clears
    organize_undo_scope when no active rows remain for the scope."""
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT organize_undo_scope, COALESCE(organize_undo_ticks, 0) AS ticks "
        "FROM sources WHERE id::text = %s",
        (str(source_id),),
    )
    scope = (row or {}).get("organize_undo_scope")
    result = {"reversed": 0, "failed": 0, "remaining": 0, "gave_up": False}
    if not scope:
        return result
    ops = {_LABEL, _MOVE} if scope == "all" else ({_MOVE} if scope == "folder" else {_LABEL})
    ticks = int((row or {}).get("ticks") or 0)
    # Same two rules as `email_cleanup._run_undo`: only a check that put nothing back
    # counts towards the bound, and the next one then takes the following page, so a
    # full page that can never be put back doesn't hide the rows behind it.
    pages = max(1, math.ceil(_unreversed_count(ms, source_id, ops) / limit))
    # move before label; oldest first for stability.
    rows = (
        ms.fetch_all(
            "SELECT id, signal_url, op, reverse_token FROM email_organize_log "
            "WHERE source_id = %s AND reversed_at IS NULL AND op = ANY(%s) "
            "ORDER BY (op = 'move') DESC, id ASC LIMIT %s OFFSET %s",
            (str(source_id), list(ops), limit, (ticks % pages) * limit),
        )
        or []
    )
    if not rows:
        _finish_undo(ms, source_id)
        return result
    adapter = _adapter_for(source_id, user_id)
    client = adapter.organize_session()  # one session for the reversal batch
    try:
        for r in rows:
            try:
                put_back(ms, adapter, client, {**r, "user_id": user_id})
                result["reversed"] += 1
            except Exception as exc:  # noqa: BLE001 - counted, row stays active, retried next tick
                _log.warning(
                    "email.organize.reverse_failed url=%s type=%s",
                    r["signal_url"],
                    type(exc).__name__,
                )
                result["failed"] += 1
    finally:
        adapter.close_session(client)
    remaining = ms.fetch_one(
        "SELECT 1 FROM email_organize_log WHERE source_id = %s AND reversed_at IS NULL "
        "AND op = ANY(%s) LIMIT 1",
        (str(source_id), list(ops)),
    )
    if remaining is None:
        _finish_undo(ms, source_id)
        return result

    # LUM-729 follow-up (FP-076). Rows remain, so bound the checks that get nothing
    # done. Without it a message that can never be reversed keeps the scope set
    # forever — and because `_run_organize_tick` skips the reconcile sweep while
    # an undo reports work, that permanently disables organize for the mailbox
    # while re-opening an IMAP session every tick to retry the same doomed row.
    ticks += 0 if result["reversed"] else 1
    if ticks >= max(_UNDO_MAX_TICKS, pages):  # every page gets a try
        unreversed = _unreversed_count(ms, source_id, ops)
        # Give up LOUDLY and VISIBLY. `organize_undo_gave_up_at` is read by the
        # log route, because a silent give-up would trade one invisible failure
        # for another — which is the whole complaint LUM-729 was about.
        ms.execute(
            "UPDATE sources SET organize_undo_scope = NULL, organize_undo_ticks = 0, "
            "organize_undo_gave_up_at = NOW() WHERE id::text = %s",
            (str(source_id),),
        )
        _log.warning(
            "email.organize.undo_gave_up source_id=%s scope=%s ticks=%d unreversed=%d "
            "— organize resumes; these messages stay where Lumogis put them",
            source_id,
            scope,
            ticks,
            unreversed,
        )
        result["gave_up"] = True
        return result

    ms.execute(
        "UPDATE sources SET organize_undo_ticks = %s WHERE id::text = %s",
        (ticks, str(source_id)),
    )
    result["remaining"] = 1
    return result


def _unreversed_count(ms, source_id: str, ops: set) -> int:
    """How many rows are still to reverse; -1 if the count failed."""
    try:
        row = ms.fetch_one(
            "SELECT COUNT(*) AS n FROM email_organize_log "
            "WHERE source_id = %s AND reversed_at IS NULL AND op = ANY(%s)",
            (str(source_id), list(ops)),
        )
        return int((row or {}).get("n") or 0)
    except Exception:  # noqa: BLE001 - a diagnostic must never break the give-up
        return -1


def _finish_undo(ms, source_id: str) -> None:
    """The undo completed. Clear the scope, reset the tick counter so the NEXT
    undo gets a full budget, and clear any previous give-up stamp — a successful
    undo means the stale warning must not keep showing."""
    ms.execute(
        "UPDATE sources SET organize_undo_scope = NULL, organize_undo_ticks = 0, "
        "organize_undo_gave_up_at = NULL WHERE id::text = %s",
        (str(source_id),),
    )
