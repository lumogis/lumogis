# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Moving a mail to another category, the steps of the last 30 days, and their undo.

Every change is a step (``email_sort_step``). A move changes the category in the database
at once; the mailbox follows in the mail check (:func:`steps_tick`). Doing and undoing are
the same operation, :func:`_put`: give this mail these labels and this place. Undo asks for
the state from before, which each item of a step keeps.

A move the user makes in their own mail app is noticed by :func:`noticed_tick`: the category
follows, the mailbox is left as it is.

A wanted folder of None is the inbox and ``''`` the folder of the mail's category. A mail
is in the folder of its active move row, else in the folder where the user filed it in their
own mail app (``signals.own_folder``), else in the inbox.
"""

from __future__ import annotations

import imaplib
import json
import logging

from actions.errors import PermanentActionError
from fastapi import HTTPException

import config
from services import email_cleanup as ec
from services import email_folders
from services import email_organize as eo
from services import email_providers
from services import email_taxonomy

_log = logging.getLogger(__name__)

_KEEP = "30 days"
_WAIT = "7 days"  # for an answer about a folder
_TICK_LIMIT = 200
_LIST_LIMIT = 200  # older mails in an offer
_MATCH_LIMIT = 20_000  # known mails looked through for them
_STEPS_LIMIT = 1000  # in the list; more than a busy mailbox makes in 30 days
_TITLES = 20


class _NothingUndone(Exception):
    """Rolls an undo back, so that the step can still be undone later."""

    def __init__(self, kept: int, rule_ids: set[str]) -> None:
        self.kept, self.rule_ids = kept, rule_ids


def _error(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


def _own_step(ms, user_id: str, step_id: int) -> dict:
    step = ms.fetch_one(
        "SELECT id, source_id::text AS source_id, kind, to_slug, sender, rule_id, state "
        "FROM email_sort_step WHERE id = %s AND user_id = %s",
        (step_id, user_id),
    )
    if step is None:
        raise _error(404, "not_found")
    return step


def _filed(user_id: str, opt, slug: str, done: bool) -> bool:
    """Whether the user's choices file a mail of ``slug`` that is in the inbox."""
    if not opt.folder_on or slug not in eo._movable(user_id, opt.folder_slugs):
        return False
    return done or email_taxonomy.category_of(user_id, slug) in eo.FILED_AT_ONCE


def _labelled(user_id: str, opt, slug: str) -> bool:
    return opt.label_on and (
        opt.label_slugs is None or slug in eo._covered(user_id, opt.label_slugs)
    )


def _marked_done(ms, user_id: str, signal_ids: list[str]) -> set[str]:
    """Which of these mails are Done, on the mail or on its household copy."""
    # SCOPE-EXEMPT: the owner's own triage marks.
    rows = ms.fetch_all(
        "SELECT m.id::text AS id FROM unnest(%s::uuid[]) m(id) WHERE ("
        "SELECT st.status FROM signal_triage st WHERE st.user_id = %s AND st.signal_id IN ("
        "SELECT c.signal_id FROM signals c WHERE (c.signal_id = m.id OR c.published_from = m.id) "
        "AND NOT c.sender_hidden) ORDER BY st.updated_at DESC LIMIT 1) = 'done'",
        (signal_ids, user_id),
    )
    return {r["id"] for r in rows or []}


def _ledger_rows(ms, user_id: str, urls: list[str]) -> dict[str, dict[str, dict]]:
    """``{url: {op: the active row}}``."""
    # SCOPE-EXEMPT: the owner's own ledger rows.
    rows = ms.fetch_all(
        "SELECT id, signal_url, op, target, step_id, reverse_token FROM email_organize_log "
        "WHERE user_id = %s AND signal_url = ANY(%s) AND reversed_at IS NULL",
        (user_id, urls),
    )
    found: dict[str, dict[str, dict]] = {}
    for r in rows or []:
        found.setdefault(r["signal_url"], {})[r["op"]] = r
    return found


def _open_items(ms, signal_ids: list[str], but: int = 0) -> dict[str, dict]:
    rows = ms.fetch_all(
        "SELECT step_id, signal_id::text AS signal_id, want_folder, want_labeled "
        "FROM email_sort_step_item WHERE signal_id = ANY(%s::uuid[]) AND state = 'open' "
        "AND step_id <> %s ORDER BY step_id",
        (signal_ids, but),
    )
    return {r["signal_id"]: r for r in rows or []}


def _replace_items(ms, items: dict[str, dict]) -> None:
    """A newer decision about these mails: what still waits for them is over."""
    for item in items.values():
        ms.execute(
            "UPDATE email_sort_step_item SET state = 'done' "
            "WHERE step_id = %s AND signal_id = %s AND state = 'open'",
            (item["step_id"], item["signal_id"]),
        )
    for step_id in {item["step_id"] for item in items.values()}:
        _close_step(ms, step_id)


def _close_step(ms, step_id: int) -> None:
    ms.execute(
        "UPDATE email_sort_step SET state = CASE state WHEN 'undoing' THEN 'undone' "
        "ELSE 'done' END WHERE id = %s AND state IN ('open', 'undoing') AND NOT EXISTS "
        "(SELECT 1 FROM email_sort_step_item WHERE step_id = %s AND state = 'open')",
        (step_id, step_id),
    )


def _set_category(ms, user_id: str, signal_id: str, slug: str, extra, by_user) -> None:
    """The mail and its household copies. ``by_user`` None leaves the mark as it is; True
    also forgets the rule that sorted it."""
    # SCOPE-EXEMPT: the owner's own mail and its household copies.
    ms.execute(
        "UPDATE signals SET category = %s, extra_labels = %s, "
        "sorted_by_user = COALESCE(%s, sorted_by_user), "
        "sort_rule_id = CASE WHEN %s THEN NULL ELSE sort_rule_id END "
        "WHERE user_id = %s AND (signal_id = %s OR published_from = %s)",
        (slug, list(extra), by_user, bool(by_user), user_id, signal_id, signal_id),
    )


def _labels_kept(user_id: str, extra, to: str) -> list[str]:
    """Further labels that stay with a mail moved to ``to``: those of its new category."""
    category = email_taxonomy.category_of(user_id, to)
    return [
        x for x in extra or [] if x != to and email_taxonomy.category_of(user_id, x) == category
    ]


def _leave_cleanups(ms, user_id: str, urls: list[str]) -> None:
    """The user's decision is newer than a proposal that still waits."""
    ms.execute(
        "DELETE FROM email_cleanup_item i USING email_cleanup_job j "
        "WHERE j.id = i.job_id AND j.user_id = %s AND j.state = ANY(%s) "
        "AND i.signal_url = ANY(%s)",
        (user_id, list(ec._ACTIVE_STATES), urls),
    )


def _queue_checks(user_id: str, source_ids) -> None:
    from signals.feed_monitor import enqueue_sync_now

    for source_id in source_ids:
        try:
            enqueue_sync_now(source_id, user_id)
        except Exception as exc:  # noqa: BLE001 - the next check does it
            _log.warning(
                "email_moves_queue_failed source_id=%s type=%s", source_id, type(exc).__name__
            )


# ---- move -----------------------------------------------------------------


def move(user_id: str, signal_ids: list[str], to: str, after_step: int | None = None) -> dict:
    """Move these mails to ``to``; one step per mailbox."""
    if to == "other" or to not in email_taxonomy.enabled_slugs(user_id):
        raise _error(422, "unknown_category")
    ms = config.get_metadata_store()
    after = None
    if after_step is not None:
        after = _own_step(ms, user_id, after_step)
        if after["to_slug"] != to:
            raise _error(404, "not_found")
    ids = [str(i) for i in signal_ids]
    rows = ms.fetch_all(
        "SELECT r.signal_id::text AS asked, s.signal_id::text AS signal_id, s.source_id, "
        "s.url, s.category, s.extra_labels, s.from_addr, s.sorted_by_user, s.own_folder, "
        "EXISTS (SELECT 1 FROM "
        "email_organize_log l WHERE l.signal_url = s.url AND l.user_id = s.user_id "
        "AND l.op = 'trash' AND l.reversed_at IS NULL) AS trashed "
        "FROM signals r JOIN signals s ON s.signal_id = COALESCE(r.published_from, r.signal_id) "
        "AND s.user_id = r.user_id AND s.scope = 'personal' "
        "JOIN sources src ON src.id::text = s.source_id AND src.user_id = s.user_id "
        "AND src.source_type = 'imap' "
        "WHERE r.signal_id = ANY(%s::uuid[]) AND r.user_id = %s AND NOT s.sender_hidden",
        (ids, user_id),
    )
    found = {r["asked"]: r for r in rows or [] if not r["trashed"]}
    skipped = [i for i in ids if i not in found]
    mails = {r["signal_id"]: r for r in found.values() if r["category"] != to}
    steps, waiting = [], set()
    by_source: dict[str, list[dict]] = {}
    for mail in mails.values():
        by_source.setdefault(mail["source_id"], []).append(mail)
    with ms.transaction():
        for source_id, group in by_source.items():
            step_id, open_ = _move_in(ms, user_id, source_id, group, to, after)
            steps.append(step_id)
            if open_:
                waiting.add(source_id)
        if mails:
            _leave_cleanups(ms, user_id, [m["url"] for m in mails.values()])
    _queue_checks(user_id, waiting)
    return {"steps": steps, "moved": len(mails), "skipped": skipped}


def _move_in(ms, user_id, source_id, mails, to, after) -> tuple[int, bool]:
    """The step of one mailbox; also whether the mailbox has something to do."""
    opt = eo._opt_in_for(source_id, bypass_cache=True)
    ids = [m["signal_id"] for m in mails]
    ledger = _ledger_rows(ms, user_id, [m["url"] for m in mails])
    pending = _open_items(ms, ids)
    done = _marked_done(ms, user_id, ids)
    people = email_taxonomy.category_of(user_id, to) == eo._PEOPLE
    items = []
    for mail in mails:
        rows = ledger.get(mail["url"], {})
        earlier = pending.get(mail["signal_id"])
        if earlier:  # the mailbox just hasn't caught up
            folder, labelled = earlier["want_folder"], earlier["want_labeled"]
        else:
            folder = rows["move"]["target"] if "move" in rows else None
            labelled = "label" in rows
        if folder is None:  # not moved by Lumogis; the user may have filed it
            folder = mail["own_folder"]
        if folder is not None:  # what is filed stays filed; People has no folder
            want = None if people else ""
        else:
            want = "" if _filed(user_id, opt, to, mail["signal_id"] in done) else None
        want_labeled = labelled or _labelled(user_id, opt, to)
        # An earlier item that was still open may be in a mail check's hands right now.
        open_ = bool(rows or earlier) or want is not None or want_labeled
        items.append((mail, folder, labelled, want, want_labeled, open_))
    senders = {m["from_addr"] for m in mails}
    sender = senders.pop() if len(senders) == 1 else ""
    open_ = any(item[-1] for item in items)
    step_id = ms.fetch_one(
        "INSERT INTO email_sort_step (user_id, source_id, kind, to_slug, sender, rule_id, state) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            user_id,
            source_id,
            "older" if after else "moved",
            to,
            sender,
            after["rule_id"] if after else None,
            "open" if open_ else "done",
        ),
    )["id"]
    _replace_items(ms, pending)
    for mail, folder, labelled, want, want_labeled, item_open in items:
        ms.execute(
            "INSERT INTO email_sort_step_item (step_id, signal_id, prev_slug, prev_extra, "
            "prev_folder, prev_labeled, prev_by_user, want_folder, want_labeled, state) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                step_id,
                mail["signal_id"],
                mail["category"],
                list(mail["extra_labels"] or []),
                folder,
                labelled,
                mail["sorted_by_user"],
                want,
                want_labeled,
                "open" if item_open else "done",
            ),
        )
        extra = _labels_kept(user_id, mail["extra_labels"], to)
        _set_category(ms, user_id, mail["signal_id"], to, extra, True)
    return step_id, open_


# ---- the mail check -------------------------------------------------------


def auto_step(ms, source_id: str, user_id: str, slug: str, signal_url: str) -> int | None:
    """The step that collects what the mail checks do by themselves: one per mailbox,
    category and day. Not one from before a later step of this mail, which would make the
    new work look older than that."""
    row = ms.fetch_one(
        "SELECT id FROM email_sort_step t WHERE source_id = %s AND user_id = %s "
        "AND kind = 'auto' AND to_slug = %s AND state = 'done' "
        "AND created_at > NOW() - INTERVAL '24 hours' "
        "AND NOT EXISTS (SELECT 1 FROM email_sort_step_item i "
        "JOIN signals s ON s.signal_id = i.signal_id "
        "WHERE s.url = %s AND s.user_id = t.user_id AND NOT s.sender_hidden "
        "AND i.step_id > t.id) "
        "ORDER BY id DESC LIMIT 1",
        (str(source_id), user_id, slug, signal_url),
    )
    if row is None:
        row = ms.fetch_one(
            "INSERT INTO email_sort_step (user_id, source_id, kind, to_slug) "
            "VALUES (%s, %s, 'auto', %s) RETURNING id",
            (user_id, str(source_id), slug),
        )
    return row["id"] if row else None


def close_open(source_id: str) -> None:
    """Undoing all sorting of a mailbox: nothing is left to do for its steps."""
    ms = config.get_metadata_store()
    ms.execute(
        "UPDATE email_sort_step_item SET state = 'done' WHERE state = 'open' AND step_id IN "
        "(SELECT id FROM email_sort_step WHERE source_id::text = %s)",
        (str(source_id),),
    )
    ms.execute(
        "UPDATE email_sort_step SET state = CASE state WHEN 'undoing' THEN 'undone' "
        "ELSE 'done' END WHERE source_id::text = %s AND state IN ('open', 'undoing')",
        (str(source_id),),
    )


def steps_tick(source) -> None:
    """Bring the mailbox up to the steps that wait for it."""
    ms = config.get_metadata_store()
    source_id, user_id = str(source.id), source.user_id
    ms.execute(
        "DELETE FROM email_sort_step WHERE source_id = %s AND created_at < NOW() - %s::interval",
        (source_id, _KEEP),
    )
    items = ms.fetch_all(
        "SELECT i.step_id, i.signal_id::text AS signal_id FROM email_sort_step_item i "
        "JOIN email_sort_step t ON t.id = i.step_id "
        "WHERE t.source_id = %s AND t.state IN ('open', 'undoing') AND i.state = 'open' "
        # Random, so that mail waiting for a folder can't hold the rest.
        "ORDER BY random() LIMIT %s",
        (source_id, _TICK_LIMIT),
    )
    if not items:
        return
    adapter = eo._adapter_for(source_id, user_id)
    client = adapter.organize_session()
    failures = 0
    try:
        for item in items:
            try:
                failed = _work(ms, adapter, client, source_id, user_id, item)
            except (imaplib.IMAP4.abort, OSError) as exc:  # a lost connection uses no try
                _log.warning(
                    "email_moves_connection_lost step_id=%s type=%s",
                    item["step_id"],
                    type(exc).__name__,
                )
                break
            if failed is not None:
                failures = failures + 1 if failed else 0
            if failures == 3:  # it may be the connection: leave the rest their tries
                break
    finally:
        adapter.close_session(client)
        for step_id in {item["step_id"] for item in items}:
            _close_step(ms, step_id)


def _work(ms, adapter, client, source_id, user_id, item: dict) -> bool | None:
    """One item. True: it failed; False: it worked; None: it waits or is gone."""
    key = (item["step_id"], item["signal_id"])
    # Read just now: an undo or another move may have come while the check worked.
    mail = ms.fetch_one(
        "SELECT i.want_folder, i.want_labeled, i.tries_left, "
        "t.created_at < NOW() - %s::interval AS expired, s.url, s.category, s.extra_labels, "
        "s.email_message_id, s.own_folder, s.sender_hidden FROM email_sort_step_item i "
        "JOIN email_sort_step t ON t.id = i.step_id "
        "JOIN signals s ON s.signal_id = i.signal_id "
        "WHERE i.step_id = %s AND i.signal_id = %s AND i.state = 'open'",
        (_WAIT, *key),
    )
    if mail is None:
        return None
    mail.update(signal_id=item["signal_id"], source_id=source_id, user_id=user_id)
    state, tries, failed = "done", mail["tries_left"], False
    if mail["sender_hidden"]:  # hidden senders' mail is never touched
        ms.execute(
            "UPDATE email_sort_step_item SET state = 'left' WHERE step_id = %s AND signal_id = %s",
            key,
        )
        return None
    try:
        if not _put(ms, adapter, client, mail, item["step_id"]):
            if not mail["expired"]:
                return None
            state, failed = "left", None
    except (imaplib.IMAP4.abort, OSError):
        raise
    except PermanentActionError as exc:
        _log.info("email_moves_left step_id=%s reason=%s", item["step_id"], exc.code)
        state = "left"
    except Exception as exc:  # noqa: BLE001 - tried again at the next check
        _log.warning("email_moves_failed step_id=%s type=%s", item["step_id"], type(exc).__name__)
        tries, failed = tries - 1, True
        state = "left" if tries <= 0 else "open"
    # Closed only if it still asks for what was just done.
    ms.execute(
        "UPDATE email_sort_step_item i SET state = %s, tries_left = %s "
        "WHERE i.step_id = %s AND i.signal_id = %s AND i.state = 'open' "
        "AND i.want_folder IS NOT DISTINCT FROM %s AND i.want_labeled = %s "
        "AND EXISTS (SELECT 1 FROM signals s WHERE s.signal_id = i.signal_id "
        "AND s.category = %s AND s.extra_labels = %s::text[] AND NOT s.sender_hidden)",
        (
            state,
            tries,
            *key,
            mail["want_folder"],
            mail["want_labeled"],
            mail["category"],
            list(mail["extra_labels"] or []),
        ),
    )
    return failed


def _active_move(ms, url: str, user_id: str) -> dict | None:
    return ms.fetch_one(
        "SELECT id, signal_url, user_id, target, reverse_token FROM email_organize_log "
        "WHERE signal_url = %s AND user_id = %s AND op = 'move' AND reversed_at IS NULL",
        (url, user_id),
    )


def _put(ms, adapter, client, mail: dict, step_id: int) -> bool:
    """Give the mail its wanted labels and place; False while a folder waits for an
    answer. It compares with the ledger first, so running it again changes nothing."""
    path = mail["want_folder"]
    if path == "":
        path = email_folders.folder_for(
            ms, adapter, client, mail["source_id"], mail["user_id"], mail["category"]
        )
        if path is None:
            return False
    url = mail["url"]
    row = _active_move(ms, url, mail["user_id"])
    if row and (path is None or path == eo._json(row["reverse_token"], {}).get("mailbox")):
        eo.put_back(ms, adapter, client, row)
        url = ms.fetch_one(
            "SELECT url FROM signals WHERE signal_id = %s AND NOT sender_hidden",
            (mail["signal_id"],),
        )["url"]
        row = None
    elif row and path != row["target"]:
        adapter.ensure_folder(client, path)
        eo._rehome_one(ms, adapter, client, row, path)
        row = {**row, "target": path}
    here = row["target"] if row else mail["own_folder"] or "INBOX"
    refusal = None
    try:  # labels come first, as everywhere
        if not _set_labels(ms, adapter, client, {**mail, "url": url}, here, step_id):
            return False
    except PermanentActionError as exc:
        # A server without labels still files; there is nothing the user could do.
        if exc.code != "needs_folder_move":
            refusal = exc
    if row is None and path and path != here:
        file = _file_from_own_folder if mail["own_folder"] else _file_from_inbox
        file(ms, adapter, client, {**mail, "url": url}, path, step_id)
    if refusal:
        raise refusal
    return True


def _file_from_inbox(ms, adapter, client, mail: dict, path: str, step_id: int) -> None:
    eo._apply_one(
        adapter,
        client=client,
        op=eo._MOVE,
        source_id=mail["source_id"],
        user_id=mail["user_id"],
        signal_url=mail["url"],
        slug=mail["category"],
        step_id=step_id,
        path=path,
    )


def _file_from_own_folder(ms, adapter, client, mail: dict, path: str, step_id: int) -> None:
    """A move by Message-ID; undo puts the mail back into the user's folder."""
    adapter.ensure_folder(client, path)
    own = mail["own_folder"]
    added = adapter.move_by_message_id(client, mail["email_message_id"], own, path)
    token = {
        "source_id": mail["source_id"],
        "op": "move",
        "mailbox": own,
        "message_id": mail["email_message_id"],
        "target": path,
    }
    if added is not None:
        token["added"] = added
    ms.execute(
        "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
        "reverse_token, step_id) VALUES (%s, %s, %s, 'move', %s, %s::jsonb, %s)",
        (mail["user_id"], mail["source_id"], mail["url"], path, json.dumps(token), step_id),
    )


def _set_labels(ms, adapter, client, mail: dict, here: str, step_id: int) -> bool:
    """Set the labels of a mail that is in ``here``; False while a folder is waited for."""
    url, user_id, source_id = mail["url"], mail["user_id"], mail["source_id"]
    old = ec._active_label(ms, url, user_id)
    token = eo._json(old["reverse_token"], {}) if old else {}
    ours = token.get("added", [old["target"]]) if old else []
    message_id = mail["email_message_id"] or token.get("message_id")
    if not mail["want_labeled"]:
        if old:
            adapter.set_labels(client, folder=here, message_id=message_id, remove=ours, add=[])
            _hand_to_move(ms, url, user_id, here, ours)
            ms.execute(
                "UPDATE email_organize_log SET reversed_at = NOW() WHERE id = %s", (old["id"],)
            )
        return True
    slug, extra = mail["category"], list(mail["extra_labels"] or [])
    apply = {"source_id": source_id, "user_id": user_id, "slug": slug, "extra": extra}
    if old and ec._has_label(ms, old, apply):
        return True
    pairs = eo.label_pairs(ms, adapter, client, source_id, user_id, slug, extra)
    if pairs is None:
        return False
    put = eo.swap_labels(adapter, client, here, message_id, ours, pairs)
    _hand_to_move(ms, url, user_id, here, ours)
    new = {
        "source_id": source_id,
        "op": "label",
        "mailbox": mail["own_folder"] or "INBOX",  # where it is once a move is taken back
        "message_id": message_id,
        **put,
    }
    if old:
        ms.execute(
            "UPDATE email_organize_log SET target = %s, label_kind = %s, "
            "reverse_token = %s::jsonb WHERE id = %s",
            (put["target"], put["label_kind"], json.dumps(new), old["id"]),
        )
    else:
        ms.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
            "label_kind, reverse_token, step_id) VALUES (%s, %s, %s, 'label', %s, %s, "
            "%s::jsonb, %s)",
            (user_id, source_id, url, put["target"], put["label_kind"], json.dumps(new), step_id),
        )
    return True


def _hand_to_move(ms, url: str, user_id: str, here: str, ours: list) -> None:
    """The label of the folder the mail is filed in can't stay in the label row. If
    Lumogis had put it on, the move remembers that, so moving back takes it off."""
    if here not in ours:
        return
    row = _active_move(ms, url, user_id)
    if row is None:
        return
    token = eo._json(row["reverse_token"], {})
    if token.get("added") == []:
        eo._retarget(ms, row["id"], {**token, "added": [here]})


# ---- moves in the user's own mail app --------------------------------------


def noticed_tick(source) -> None:
    """Mail that the user put into one of Lumogis's folders in their own mail app: sort it
    that way. Nothing in the mailbox is changed."""
    ms = config.get_metadata_store()
    source_id, user_id = str(source.id), source.user_id
    enabled = email_taxonomy.enabled_slugs(user_id)
    # Not People's folder: mail is never filed there (on Gmail its label has one).
    folders = [
        f
        for f in ms.fetch_all(
            "SELECT slug, path, seen_uid, seen_uidvalidity FROM email_mailbox_folder "
            "WHERE source_id = %s AND status IN ('made', 'chosen') AND slug <> %s ORDER BY slug",
            (source_id, eo._PEOPLE),
        )
        if f["slug"] in enabled
    ]
    if not folders:
        return
    adapter = eo._adapter_for(source_id, user_id)
    client = adapter.organize_session()
    try:
        for folder in folders:
            found = adapter.new_in_folder(
                client, folder["path"], folder["seen_uid"], folder["seen_uidvalidity"]
            )
            if found is None:
                continue
            validity, last, mails = found
            ids = [mid for _uid, mid, in_inbox in mails if mid and not in_inbox]
            with ms.transaction():
                if ids:
                    _notice(ms, user_id, source_id, folder, ids)
                ms.execute(
                    "UPDATE email_mailbox_folder SET seen_uid = %s, seen_uidvalidity = %s "
                    "WHERE source_id = %s AND slug = %s AND path = %s",
                    (last, validity, source_id, folder["slug"], folder["path"]),
                )
    finally:
        adapter.close_session(client)


def _notice(ms, user_id: str, source_id: str, folder: dict, message_ids: list[str]) -> None:
    """Which of the mail now in this folder the user moved there."""
    slug, path = folder["slug"], folder["path"]
    # Only a Message-ID that leads to exactly one mail of this mailbox.
    # SCOPE-EXEMPT: the owner's own personal mail.
    rows = ms.fetch_all(
        "SELECT * FROM (SELECT s.signal_id::text AS signal_id, s.url, s.category, "
        "s.extra_labels, s.from_addr, s.sorted_by_user, s.own_folder, s.sender_hidden, "
        "COUNT(*) OVER (PARTITION BY s.email_message_id) AS copies FROM signals s "
        "WHERE s.user_id = %s AND s.source_id = %s AND s.scope = 'personal' "
        "AND s.email_message_id = ANY(%s)) m WHERE copies = 1 AND NOT sender_hidden",
        (user_id, source_id, message_ids),
    )
    ledger = _ledger_rows(ms, user_id, [r["url"] for r in rows or []])
    waiting = _open_items(ms, [r["signal_id"] for r in rows or []])
    by_sender: dict[str, list[dict]] = {}
    for mail in rows or []:
        active = ledger.get(mail["url"], {})
        in_own = mail["own_folder"] == path and "move" not in active
        if mail["signal_id"] in waiting or in_own or _named(active, path):
            continue
        if path == email_folders.known_path(ms, source_id, mail["category"]):
            # Sorted so already; the next move has to know where the mail is.
            if "move" in active:
                _follow_user(ms, active["move"], path)
            else:
                _is_in(ms, user_id, mail, path)
            continue
        by_sender.setdefault(mail["from_addr"], []).append(mail)
        if "move" in active:
            _follow_user(ms, active["move"], path)
        else:
            _is_in(ms, user_id, mail, path)
    for sender, mails in by_sender.items():
        _noticed_step(ms, user_id, source_id, slug, sender, mails)


def _named(active: dict, path: str) -> bool:
    """Whether Lumogis itself put the mail into ``path``: its folder or one of its labels."""
    if "move" in active and active["move"]["target"] == path:
        return True
    token = eo._json(active["label"]["reverse_token"], {}) if "label" in active else {}
    return path in token.get("targets", [])


def _follow_user(ms, row: dict, path: str) -> None:
    """Lumogis had filed the mail and the user moved it on: the row follows."""
    token = {**eo._json(row["reverse_token"], {}), "target": path}
    if token.get("mailbox") == path:  # back where it was taken from: nothing left to undo
        ms.execute("UPDATE email_organize_log SET reversed_at = NOW() WHERE id = %s", (row["id"],))
        return
    if "added" in token:
        token["added"] = []  # the user put this label on: it isn't taken off again
    eo._retarget(ms, row["id"], token)


def _is_in(ms, user_id: str, mail: dict, path: str) -> None:
    """The user filed the mail themselves. No ledger row: undoing all sorting must not
    pull it out of their folder."""
    # SCOPE-EXEMPT: the owner's own mail, its household copies and its ledger row.
    ms.execute(
        "UPDATE signals SET own_folder = %s WHERE user_id = %s "
        "AND (signal_id = %s OR published_from = %s)",
        (path, user_id, mail["signal_id"], mail["signal_id"]),
    )
    ms.execute(
        "UPDATE email_organize_log SET reverse_token = jsonb_set(reverse_token, '{mailbox}', "
        "to_jsonb(%s::text)) WHERE signal_url = %s AND user_id = %s AND op = 'label' "
        "AND reversed_at IS NULL",
        (path, mail["url"], user_id),
    )


def _noticed_step(ms, user_id, source_id, slug: str, sender: str, mails: list[dict]) -> None:
    """Sort these mails as the user did, as one step that asks about the sender."""
    # Asked once per sender and place, and not when a rule does it already.
    # SCOPE-EXEMPT: per-user table (no scope column).
    asked = ms.fetch_one(
        "SELECT 1 FROM email_sort_step WHERE user_id = %s AND kind = 'app' AND to_slug = %s "
        "AND sender = %s AND created_at > NOW() - %s::interval LIMIT 1",
        (user_id, slug, sender, _KEEP),
    )
    ask = (
        not asked
        and "@" in sender
        and email_taxonomy.can_rule(sender)
        and not _rule_sends(user_id, sender, slug)
    )
    step_id = ms.fetch_one(
        "INSERT INTO email_sort_step (user_id, source_id, kind, to_slug, sender, ask) "
        "VALUES (%s, %s, 'app', %s, %s, %s) RETURNING id",
        (user_id, source_id, slug, sender, ask),
    )["id"]
    for mail in mails:
        ms.execute(
            "INSERT INTO email_sort_step_item (step_id, signal_id, prev_slug, prev_extra, state) "
            "VALUES (%s, %s, %s, %s, 'done')",
            (step_id, mail["signal_id"], mail["category"], list(mail["extra_labels"] or [])),
        )
        extra = _labels_kept(user_id, mail["extra_labels"], slug)
        _set_category(ms, user_id, mail["signal_id"], slug, extra, True)
    _leave_cleanups(ms, user_id, [m["url"] for m in mails])


# ---- undo -----------------------------------------------------------------


def undo(user_id: str, step_id: int) -> dict:
    """Put back what the step did, for the mail that is still where the step put it."""
    ms = config.get_metadata_store()
    step = _own_step(ms, user_id, step_id)
    if step["kind"] == "app":
        raise _error(422, "no_undo")
    try:
        with ms.transaction():
            claimed = ms.fetch_one(
                "UPDATE email_sort_step SET state = 'undoing' "
                "WHERE id = %s AND state IN ('open', 'done') RETURNING id",
                (step_id,),
            )
            if claimed is None:
                raise _error(409, "already_undone")
            if step["kind"] == "auto":
                _make_items(ms, user_id, step)
            undone, kept, rule_ids = _reopen(ms, user_id, step)
            if not undone:
                raise _NothingUndone(kept, rule_ids)
            _close_step(ms, step_id)
    except _NothingUndone as nothing:
        undone, kept, rule_ids = 0, nothing.kept, nothing.rule_ids
    if step["rule_id"]:
        rule_ids.add(step["rule_id"])
    rules = [
        r for r in email_taxonomy.list_rules(user_id) if r["enabled"] and r["rule_id"] in rule_ids
    ]
    if undone:
        _queue_checks(user_id, [step["source_id"]])
    return {"undone": undone, "kept": kept, "rules": rules}


def _make_items(ms, user_id: str, step: dict) -> None:
    """An automatic step has no items: they come from its ledger rows. The state from
    before is today's without what this step wrote."""
    rows = ms.fetch_all(
        "SELECT DISTINCT s.signal_id::text AS signal_id, s.url, s.category, s.extra_labels "
        "FROM email_organize_log l JOIN signals s ON s.url = l.signal_url "
        "AND s.user_id = l.user_id AND s.scope = 'personal' AND NOT s.sender_hidden "
        "WHERE l.step_id = %s AND l.user_id = %s AND l.reversed_at IS NULL",
        (step["id"], user_id),
    )
    ledger = _ledger_rows(ms, user_id, [r["url"] for r in rows or []])
    for mail in rows or []:
        active = ledger.get(mail["url"], {})
        others = {op: row for op, row in active.items() if row["step_id"] != step["id"]}
        ms.execute(
            "INSERT INTO email_sort_step_item (step_id, signal_id, prev_slug, prev_extra, "
            "prev_folder, prev_labeled, state) VALUES (%s, %s, %s, %s, %s, %s, 'done') "
            "ON CONFLICT (step_id, signal_id) DO NOTHING",
            (
                step["id"],
                mail["signal_id"],
                mail["category"],
                list(mail["extra_labels"] or []),
                others["move"]["target"] if "move" in others else None,
                "label" in others,
            ),
        )


def _reopen(ms, user_id: str, step: dict) -> tuple[int, int, set[str]]:
    """Ask for the state from before; returns ``(undone, kept, rules that sorted)``."""
    enabled = email_taxonomy.enabled_slugs(user_id)
    rows = ms.fetch_all(
        "SELECT i.signal_id::text AS signal_id, i.prev_slug, i.prev_extra, i.prev_folder, "
        "i.prev_labeled, i.prev_by_user, i.state, s.url, s.category, s.sort_rule_id, "
        "(EXISTS (SELECT 1 FROM email_sort_step_item n JOIN email_sort_step t "
        "ON t.id = n.step_id WHERE n.signal_id = i.signal_id AND n.step_id > i.step_id "
        "AND t.state IN ('open', 'done')) OR EXISTS (SELECT 1 FROM email_organize_log l "
        "JOIN email_sort_step t ON t.id = l.step_id WHERE l.signal_url = s.url "
        "AND l.reversed_at IS NULL AND l.step_id > i.step_id AND t.state IN ('open', 'done'))) "
        "AS later FROM email_sort_step_item i JOIN signals s ON s.signal_id = i.signal_id "
        "AND NOT s.sender_hidden WHERE i.step_id = %s",
        (step["id"],),
    )
    ledger = _ledger_rows(ms, user_id, [r["url"] for r in rows or []])
    undone, kept, rule_ids = [], 0, set()
    for row in rows or []:
        if step["kind"] == "auto" and row["sort_rule_id"]:
            rule_ids.add(row["sort_rule_id"])
        if row["category"] != step["to_slug"] or row["later"]:
            kept += 1
        else:
            undone.append(row)
    ms.execute(
        "UPDATE email_sort_step_item SET state = 'done' WHERE step_id = %s AND state = 'open'",
        (step["id"],),
    )
    _replace_items(ms, _open_items(ms, [r["signal_id"] for r in undone], but=step["id"]))
    for row in undone:
        slug = row["prev_slug"]
        if slug not in enabled:
            category = email_taxonomy.category_of(user_id, slug)
            slug = category if category in enabled else "other"
        extra = [x for x in row["prev_extra"] or [] if x in enabled]
        # An automatic step leaves the category, so also whose it is.
        by_user = None if step["kind"] == "auto" else row["prev_by_user"]
        _set_category(ms, user_id, row["signal_id"], slug, extra, by_user)
        # An item that was still open may be in a mail check's hands right now.
        open_ = (
            row["state"] == "open"
            or row["url"] in ledger
            or row["prev_folder"] is not None
            or row["prev_labeled"]
        )
        ms.execute(
            "UPDATE email_sort_step_item SET want_folder = prev_folder, "
            "want_labeled = prev_labeled, state = %s, tries_left = 3 "
            "WHERE step_id = %s AND signal_id = %s",
            ("open" if open_ else "done", step["id"], row["signal_id"]),
        )
    return len(undone), kept, rule_ids


# ---- the offer ------------------------------------------------------------


# Endings that many companies share, so they are nobody's domain.
_SHARED_ENDINGS = frozenset(
    """
    com.au net.au org.au edu.au gov.au asn.au id.au co.uk org.uk net.uk ac.uk gov.uk ltd.uk
    plc.uk me.uk co.nz net.nz org.nz ac.nz govt.nz co.za org.za com.br co.jp ne.jp or.jp
    co.in com.sg com.hk co.kr com.mx com.tr com.ar com.cn co.il or.at co.at
    """.split()
)


def _domain_of(sender: str) -> str | None:
    """The sender's company: None for a shared mail provider or a shared ending."""
    domain = sender.rsplit("@", 1)[-1] if "@" in sender else ""
    if not email_taxonomy.can_rule(domain) or domain in email_providers.PRIVATE_MAIL_DOMAINS:
        return None
    if "." not in domain or domain.lower() in _SHARED_ENDINGS:
        return None
    return domain


def _rule_sends(user_id: str, sender: str, slug: str) -> bool:
    for rule in email_taxonomy.load_rules(user_id):
        if email_taxonomy.match_rule(rule["match"], title="", headers={}, sender=sender):
            return rule["category"] == slug
    return False


def like(user_id: str, step_id: int, by: str = "sender") -> dict:
    """Other mail like that of the step, for the offer after a move: from the same sender
    (``by="sender"``) or the same company (``by="domain"``)."""
    ms = config.get_metadata_store()
    step = _own_step(ms, user_id, step_id)
    sender, slug, source_id = step["sender"], step["to_slug"], step["source_id"]
    out = {
        "sender": sender,
        "domain": None,
        "future": False,
        "folder": None,
        "mails": [],
        "more": False,
        "checked": True,
    }
    if not sender:
        return out
    domain = _domain_of(sender)
    out["domain"] = domain
    if by == "domain":
        if domain is None:
            return out
        # "@domain" meets only the rules for the whole company.
        out["future"] = not _rule_sends(user_id, "@" + domain, slug)
        match = {"sender_domain": [domain]}
    else:
        ruled = "@" in sender and email_taxonomy.can_rule(sender)
        out["future"] = ruled and not _rule_sends(user_id, sender, slug)
        match = {"sender": [sender]}
    # Also what the user put somewhere before: this offer is about this sender's mail.
    rows = _older_rows(ms, user_id, match, source_id, by_user_too=True)
    return {**out, **_offer(ms, user_id, slug, rows)}


def _older_rows(
    ms,
    user_id: str,
    match: dict | None,
    source_id: str | None = None,
    *,
    ids: list[str] | None = None,
    by_user_too: bool = False,
) -> list[dict]:
    """The owner's known mail that a rule with ``match`` would meet (or the mail ``ids``),
    newest first. Never mail that is hidden, in a folder of the user's own, moved or
    trashed by Lumogis, or (unless asked) put somewhere by the user."""
    where, params = "", []
    if source_id is not None:
        where, params = where + " AND s.source_id = %s", [*params, source_id]
    if ids is not None:
        where, params = where + " AND s.signal_id = ANY(%s::uuid[])", [*params, ids]
    if not by_user_too:
        where += " AND NOT s.sorted_by_user"
    # Narrowed by sender before the limit; match_rule below has the last word.
    senders = [v.lower() for v in (match or {}).get("sender") or []]
    if senders:
        where, params = where + " AND lower(s.from_addr) = ANY(%s)", [*params, senders]
    domains = [v.lower() for v in (match or {}).get("sender_domain") or []]
    if domains:
        where += (
            " AND EXISTS (SELECT 1 FROM unnest(%s::text[]) d, "
            "LATERAL (SELECT substring(lower(s.from_addr) from '[^@]*$') AS dom) f "
            "WHERE f.dom = d OR right(f.dom, length(d) + 1) = '.' || d)"
        )
        params = [*params, domains]
    # SCOPE-EXEMPT: the owner's own personal mail.
    rows = ms.fetch_all(
        "SELECT s.signal_id::text AS signal_id, s.source_id, s.from_addr, s.title, s.url, "
        "s.category, COALESCE(s.published_at, s.created_at) AS date FROM signals s "
        "JOIN sources src ON src.id::text = s.source_id AND src.user_id = s.user_id "
        "AND src.source_type = 'imap' "
        f"WHERE s.user_id = %s AND s.scope = 'personal' AND NOT s.sender_hidden{where} "
        "AND s.own_folder IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM email_organize_log l WHERE l.signal_url = s.url "
        "AND l.user_id = s.user_id AND l.op IN ('move', 'trash') AND l.reversed_at IS NULL) "
        "ORDER BY s.created_at DESC LIMIT %s",
        (user_id, *params, _MATCH_LIMIT),
    )
    if match is None:
        return list(rows or [])
    return [
        r
        for r in rows or []
        if email_taxonomy.match_rule(match, title=r["title"], headers={}, sender=r["from_addr"])
    ]


def count_older(user_id: str, match: dict) -> int | None:
    """How much known mail a rule would meet; None if that can't be told from what is kept."""
    match = email_taxonomy.clean_match(match)
    if "body_contains" in match or "bulk_header" in match:
        return None
    return len(_older_rows(config.get_metadata_store(), user_id, match))


def older(user_id: str, slug: str, *, match: dict | None = None, key: str | None = None) -> dict:
    """Older mail still in the inbox that a new rule (``match``) or the mail of a suggestion
    (``key``) would bring to ``slug``, for the user to tick."""
    if slug == "other" or slug not in email_taxonomy.enabled_slugs(user_id):
        raise _error(422, "unknown_category")
    ms = config.get_metadata_store()
    if key is None:
        rows = _older_rows(ms, user_id, email_taxonomy.clean_match(match))
    else:
        from services import email_label_ideas

        match, ids = email_label_ideas.mail_of(user_id, key)
        rows = _older_rows(ms, user_id, match, ids=ids)
    return _offer(ms, user_id, slug, rows)


def _offer(ms, user_id: str, slug: str, rows: list[dict]) -> dict:
    """``{folder, mails, more, checked}``: those of ``rows`` not in ``slug`` and still in
    their inbox, and whether each would leave it."""
    rows = [r for r in rows if r["category"] != slug]
    out = {"folder": None, "mails": [], "more": len(rows) > _LIST_LIMIT, "checked": True}
    by_source: dict[str, list[dict]] = {}
    for row in rows[:_LIST_LIMIT]:
        by_source.setdefault(row["source_id"], []).append(row)
    listed: list[tuple[dict, bool]] = []
    for source_id, group in by_source.items():
        present = _in_inbox(user_id, source_id, group)
        if present is None:
            out["checked"] = False
        else:  # the date it came; Lumogis only knows when it read it
            group = [{**r, "date": present[r["url"]]} for r in group if r["url"] in present]
        opt = eo._opt_in_for(source_id, bypass_cache=True)
        done = _marked_done(ms, user_id, [r["signal_id"] for r in group])
        files = [(r, _filed(user_id, opt, slug, r["signal_id"] in done)) for r in group]
        if out["folder"] is None and any(f for _r, f in files):
            out["folder"] = _folder_name(ms, user_id, source_id, slug)
        listed += files
    listed.sort(key=lambda pair: pair[0]["date"], reverse=True)
    out["mails"] = [
        {
            "signal_id": r["signal_id"],
            "from_addr": r["from_addr"],
            "title": r["title"],
            "date": r["date"].isoformat(),
            "files": files,
        }
        for r, files in listed
    ]
    return out


def _folder_name(ms, user_id: str, source_id: str, slug: str) -> str:
    """The folder of ``slug``, or the name it gets when it is made."""
    names = email_taxonomy.label_map(user_id)
    category = email_taxonomy.category_of(user_id, slug)
    planned = "/".join(names.get(s, s) for s in dict.fromkeys([category, slug]))
    return email_folders.known_path(ms, source_id, slug) or planned


def _in_inbox(user_id: str, source_id: str, rows: list[dict]) -> dict | None:
    """``{url: date}`` of those still in the inbox; None if the mailbox can't be asked."""
    from actions.handlers.imap_writeback import _parse_imap_url

    numbered: dict[int, dict[int, str]] = {}
    for r in rows:
        parsed = _parse_imap_url(r["url"])
        if parsed:
            numbered.setdefault(parsed[1], {})[parsed[2]] = r["url"]
    if not numbered:
        return {}
    try:
        adapter = eo._adapter_for(source_id, user_id)
        return {
            urls[uid]: date
            for uidvalidity, urls in numbered.items()
            for uid, date in adapter.uids_in_inbox(uidvalidity, list(urls), timeout=5).items()
        }
    except Exception as exc:  # noqa: BLE001 - the list shows without the check
        _log.warning("email_moves_like_unchecked type=%s", type(exc).__name__)
        return None


def make_rule(user_id: str, step_id: int, like: str) -> str:
    """Always sort this sender, or this company, the way the step did. The only place
    where a mail leads to a rule: on the user's request, from the step's stored sender."""
    ms = config.get_metadata_store()
    step = _own_step(ms, user_id, step_id)
    sender = step["sender"]
    domain = _domain_of(sender)
    if "@" not in sender or (like == "domain" and domain is None):
        raise _error(422, "no_rule_possible")
    value = {"sender": sender} if like == "sender" else {"domain": domain}
    rule_id = email_taxonomy.add_sender_rule(user_id, **value, slug=step["to_slug"])
    ms.execute(
        "UPDATE email_sort_step SET rule_id = %s, ask = FALSE WHERE id = %s", (rule_id, step_id)
    )
    return rule_id


def dismiss(user_id: str, step_id: int) -> None:
    ms = config.get_metadata_store()
    _own_step(ms, user_id, step_id)
    ms.execute("UPDATE email_sort_step SET ask = FALSE WHERE id = %s", (step_id,))


# ---- recently sorted ------------------------------------------------------


def recent(user_id: str) -> list[dict]:
    """The steps and clean-ups of the last 30 days, newest first."""
    ms = config.get_metadata_store()
    entries = _recent_steps(ms, user_id) + _recent_cleanups(ms, user_id)
    entries.sort(key=lambda e: e["created_at"], reverse=True)
    return entries[:_STEPS_LIMIT]


def _recent_steps(ms, user_id: str) -> list[dict]:
    # SCOPE-EXEMPT: per-user table (no scope column).
    steps = ms.fetch_all(
        "SELECT id, source_id::text AS source_id, kind, to_slug, sender, rule_id, state, ask, "
        "created_at FROM email_sort_step WHERE user_id = %s "
        "AND created_at > NOW() - %s::interval ORDER BY created_at DESC, id DESC LIMIT %s",
        (user_id, _KEEP, _STEPS_LIMIT),
    )
    ids = [s["id"] for s in steps or []]
    mails: dict[int, list[dict]] = {}
    for row in ms.fetch_all(
        "SELECT i.step_id, i.state, s.title, s.category FROM email_sort_step_item i "
        "JOIN signals s ON s.signal_id = i.signal_id AND NOT s.sender_hidden "
        "WHERE i.step_id = ANY(%s) ORDER BY s.created_at DESC",
        (ids,),
    ):
        mails.setdefault(row["step_id"], []).append(row)
    # What ran by itself has ledger rows instead of items.
    for row in ms.fetch_all(
        "SELECT l.step_id, 'done' AS state, s.title, s.category FROM email_organize_log l "
        "JOIN signals s ON s.url = l.signal_url AND s.user_id = l.user_id "
        "AND s.scope = 'personal' AND NOT s.sender_hidden "
        "WHERE l.step_id = ANY(%s) AND l.user_id = %s AND l.reversed_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM email_sort_step_item i WHERE i.step_id = l.step_id) "
        "GROUP BY l.step_id, s.signal_id, s.title, s.category, s.created_at "
        "ORDER BY s.created_at DESC",
        (ids, user_id),
    ):
        mails.setdefault(row["step_id"], []).append(row)
    rules = {r["rule_id"]: r for r in email_taxonomy.list_rules(user_id)}
    waits: dict[str, set[str]] = {}
    out = []
    for step in steps or []:
        rows = mails.get(step["id"])
        if not rows:
            continue
        source_id = step["source_id"]
        if source_id not in waits:
            waits[source_id] = email_folders.waiting_slugs(ms, user_id, source_id)
        out.append(
            {
                "id": step["id"],
                "kind": step["kind"],
                "source_id": source_id,
                "to": step["to_slug"],
                "sender": step["sender"],
                "state": step["state"],
                "ask": step["ask"],
                "created_at": step["created_at"].isoformat(),
                "mails": len(rows),
                "left": sum(r["state"] == "left" for r in rows),
                "waiting": sum(
                    r["state"] == "open" and r["category"] in waits[source_id] for r in rows
                ),
                "rule": rules.get(step["rule_id"]),
                "titles": [r["title"] for r in rows[:_TITLES]],
            }
        )
    return out


def _recent_cleanups(ms, user_id: str) -> list[dict]:
    """The clean-ups that changed something; their undo is the clean-up's own."""
    # SCOPE-EXEMPT: the owner's own clean-ups and mailboxes.
    rows = ms.fetch_all(
        "SELECT j.id::text AS job_id, j.source_id::text AS source_id, j.state, j.window_start, "
        "j.window_end, j.created_at, COUNT(DISTINCT l.signal_url) AS mails, "
        "COUNT(*) FILTER (WHERE l.reversed_at IS NULL) AS unreversed "
        "FROM email_cleanup_job j JOIN email_organize_log l ON l.cleanup_job_id = j.id "
        "JOIN sources src ON src.id::text = j.source_id::text AND src.user_id = j.user_id "
        # SCOPE-EXEMPT: the owner's own clean-ups.
        "WHERE j.user_id = %s AND j.kind = 'window' AND j.updated_at > NOW() - %s::interval "
        "GROUP BY j.id ORDER BY j.created_at DESC LIMIT %s",
        (user_id, _KEEP, _STEPS_LIMIT),
    )
    out = []
    for job in rows or []:
        state = {"executing": "open", "undoing": "undoing"}.get(job["state"])
        out.append(
            {
                "kind": "cleanup",
                "source_id": job["source_id"],
                "job_id": job["job_id"],
                "window": {
                    "start": str(job["window_start"]) if job["window_start"] else None,
                    "end": str(job["window_end"]) if job["window_end"] else None,
                },
                "state": state or ("done" if job["unreversed"] else "undone"),
                "created_at": job["created_at"].isoformat(),
                "mails": int(job["mails"]),
            }
        )
    return out
