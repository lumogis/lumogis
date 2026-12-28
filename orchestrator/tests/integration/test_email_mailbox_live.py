# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Filing mail into the category folders: the real sweep, clean-up, adapter and routes
against a fully migrated Postgres and a small IMAP server. Skips without a server.
"""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import imaplib
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import db_migrations
import hooks
import pytest
from actions.errors import PermanentActionError
from adapters.email_imap_source import AttachmentFetchError
from adapters.email_imap_source import EmailImapSource
from adapters.postgres_store import PostgresStore
from auth import UserContext
from fastapi import HTTPException
from routes import signals as routes
from signals import feed_monitor as fm
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

import config
from services import email_cleanup as ec
from services import email_credentials
from services import email_folders
from services import email_organize as eo
from services import signal_processor

_MIGRATIONS = Path(__file__).resolve().parents[3] / "postgres" / "migrations"
_ME = "u1"
_USER = UserContext(user_id=_ME)
_BULK = "promotional_bulk"
_BILLS = "bills_finance"


def _raw(mail):
    """The whole message; ``mail["text"]`` tells two with one Message-ID apart."""
    return (
        f"Message-ID: {mail['mid']}\r\nSubject: 50% off sale\r\n"
        "From: offers@shop.example\r\nPrecedence: bulk\r\n"
        "List-Unsubscribe: <mailto:u@shop.example>\r\n\r\n"
        f"{mail.get('text', 'Half price today.')}"
    ).encode()


class _Server:
    """Mail is a set of places; on Gmail one mail is in several (its labels)."""

    def __init__(self):
        self.folders = {"INBOX": (), "Trash": (b"\\Trash",)}
        self.mail: list[dict] = []
        self.gmail, self.caps = False, {"MOVE", "UIDPLUS"}
        self.delim, self.prefix = "/", ""
        self.refuse: set[str] = set()
        self.lost: set[str] = set()
        self._uid, self.uidvalidity = 0, 100

    def add(self, mid, *places):
        mail = {"mid": mid, "at": {}, "flags": set(), "date": datetime(2026, 1, 1)}
        self.mail.append(mail)
        for place in places or ("INBOX",):
            self.put(mail, place)
        return mail["at"].get("INBOX")

    def put(self, mail, place):
        self.folders.setdefault(place, ())
        self._uid += 1
        mail["at"].setdefault(place, self._uid)

    def drag(self, mid, source, dest):
        """The user moves a mail in their own mail app."""
        mail = next(m for m in self.mail if m["mid"] == mid and source in m["at"])
        del mail["at"][source]
        self.put(mail, dest)

    def places(self, mid):
        return sorted(p for m in self.mail if m["mid"] == mid for p in m["at"])

    def flags(self, mid):
        return next(m["flags"] for m in self.mail if m["mid"] == mid)


class _Client:
    def __init__(self, server):
        self.server, self.selected = server, None

    def _here(self):
        return {m["at"][self.selected]: m for m in self.server.mail if self.selected in m["at"]}

    def select_folder(self, name, readonly=False):
        if name not in self.server.folders:
            raise imaplib.IMAP4.error(f"no folder {name}")
        self.selected = name
        return {
            b"EXISTS": len(self._here()),
            b"UIDVALIDITY": self.server.uidvalidity,
            b"UIDNEXT": self.server._uid + 1,
            b"PERMANENTFLAGS": (b"\\*",),
        }

    def search(self, criteria):
        if criteria[0] == "UID" and criteria[1].endswith(":*"):
            first, here = int(criteria[1][:-2]), sorted(self._here())
            return [u for u in here if u >= first] or here[-1:]  # as IMAP reads "n:*"
        if criteria[0] == "UID":
            return sorted({int(u) for u in criteria[1].split(",")} & set(self._here()))
        return [u for u, m in self._here().items() if m["mid"] == criteria[2]]

    def fetch(self, uids, keys):
        here = self._here()
        if keys == ["INTERNALDATE"]:
            return {u: {b"INTERNALDATE": here[u]["date"]} for u in uids if u in here}
        if keys == ["RFC822.SIZE"]:
            return {u: {b"RFC822.SIZE": len(_raw(here[u]))} for u in uids if u in here}
        if keys == ["BODY.PEEK[]"]:
            return {u: {b"BODY[]": _raw(here[u])} for u in uids if u in here}
        if "LIST-UNSUBSCRIBE" in keys[0]:  # what a mail check reads of a new mail
            return {u: {b"BODY[HEADER.FIELDS (FROM)]": _raw(here[u])} for u in uids if u in here}
        return {
            u: {b"BODY[HEADER.FIELDS (MESSAGE-ID)]": f"Message-ID: {here[u]['mid']}\r\n".encode()}
            for u in uids
            if u in here
        }

    def capabilities(self):
        extra = {"X-GM-EXT-1"} if self.server.gmail else set()
        if self.server.prefix:
            extra.add("NAMESPACE")
        return tuple(c.encode() for c in self.server.caps | extra)

    def namespace(self):
        return (((self.server.prefix, self.server.delim),), None, None)

    def move(self, uids, target):
        for uid in uids:
            mail = self._here()[uid]
            del mail["at"][self.selected]
            self.server.put(mail, target)

    def copy(self, uids, target):
        for uid in uids:
            mail = self._here()[uid]
            if not self.server.gmail:
                self.server.mail.append(mail := {**mail, "at": {}, "flags": set(mail["flags"])})
            self.server.put(mail, target)

    def expunge(self, uids):
        for uid in uids:
            del self._here()[uid]["at"][self.selected]

    def add_flags(self, uids, flags):
        for uid in uids:
            if "\\Deleted" not in flags:
                self._here()[uid]["flags"].update(flags)

    def remove_flags(self, uids, flags):
        for uid in uids:
            self._here()[uid]["flags"].difference_update(flags)

    def get_flags(self, uids):
        return {u: tuple(f.encode() for f in self._here()[u]["flags"]) for u in uids}

    def get_gmail_labels(self, uids):
        return {
            u: tuple(
                "\\Inbox" if p == "INBOX" else p
                for p in self._here()[u]["at"]
                if p != self.selected
            )
            for u in uids
        }

    def add_gmail_labels(self, uids, labels):
        for uid in uids:
            for label in labels:
                self.server.put(self._here()[uid], label)

    def remove_gmail_labels(self, uids, labels):
        for uid in uids:
            mail = self._here()[uid]
            for label in labels:
                mail["at"].pop(label, None)

    def list_folders(self, directory="", pattern="*"):
        return [(flags, self.server.delim.encode(), n) for n, flags in self.server.folders.items()]

    def folder_exists(self, name):
        return name in self.server.folders

    def create_folder(self, name):
        if name in self.server.lost:
            raise imaplib.IMAP4.abort("gone")
        if name in self.server.refuse:
            raise imaplib.IMAP4.error("NO")
        self.server.folders[name] = ()

    def logout(self):
        pass


class _World:
    def __init__(self, ms, server):
        self.ms, self.server = ms, server
        self.sid = str(uuid.uuid4())
        ms.execute(
            "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method) "
            "VALUES (%s, %s, 'Mail', 'imap', %s, 'imap_metadata')",
            (self.sid, _ME, f"imap://imap.gmail.com:993/{self.sid}"),
        )
        self.source = fm._row_to_source(ms.fetch_one("SELECT * FROM sources"))

    def url(self, mid):
        row = self.ms.fetch_one(
            "SELECT url FROM signals WHERE email_message_id = %s AND scope = 'personal' "
            "ORDER BY created_at DESC LIMIT 1",
            (mid,),
        )
        return row["url"]

    def mail(self, mid, category, *extra, age="0 seconds", places=()):
        uid = self.server.add(mid, *places)
        url = f"imap://{self.sid}/100/{uid}"
        self.ms.execute(
            "INSERT INTO signals (signal_id, user_id, source_id, title, url, category, "
            "extra_labels, email_message_id, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW() - %s::interval)",
            (str(uuid.uuid4()), _ME, self.sid, mid, url, category, list(extra), mid, age),
        )
        return url

    def mark(self, mid, status="done", user=_ME, scope="personal"):
        self.ms.execute(
            "INSERT INTO signal_triage (user_id, signal_id, status) "
            "SELECT %s, signal_id, %s FROM signals WHERE url = %s AND scope = %s "
            "ON CONFLICT (user_id, signal_id) DO UPDATE SET status = EXCLUDED.status, "
            "updated_at = NOW()",
            (user, status, self.url(mid), scope),
        )

    def household_copy(self, mid):
        self.ms.execute(
            "INSERT INTO signals (signal_id, user_id, source_id, title, url, category, scope, "
            "published_from) SELECT gen_random_uuid(), user_id, source_id, title, url, category, "
            "'shared', signal_id FROM signals WHERE url = %s",
            (self.url(mid),),
        )

    def choose(self, *folders, labels=False, existing=True):
        routes._email_organize_limiter._store.clear()
        routes.set_email_organize(
            self.sid,
            routes.EmailOrganizeUpdate(
                organize_label=bool(labels),
                organize_label_categories=None if labels in (True, False) else labels,
                organize_folder=bool(folders),
                organize_folder_categories=list(folders),
                apply_to_existing=existing,
                acknowledge_external_consumer=True,
            ),
            _USER,
        )

    def answer(self, slug, path, existing=True):
        return routes.set_email_folder(
            self.sid, slug, routes.EmailFolderChoice(path=path, existing=existing), _USER
        )

    def sweep(self, **kw):
        eo._opt_in_cache.clear()
        return eo.reconcile_tick(source_id=self.sid, user_id=_ME, **kw)

    def folders(self):
        return {r["slug"]: (r["path"], r["status"]) for r in email_folders.list_folders(self.sid)}

    def ledger(self):
        return self.ms.fetch_all(
            "SELECT op, target, reverse_token FROM email_organize_log "
            "WHERE reversed_at IS NULL ORDER BY id"
        )

    def undo(self, scope="all"):
        routes.undo_email_organize(self.sid, routes.EmailOrganizeUndo(scope=scope), _USER)
        for _ in range(3):
            eo.undo_tick(source_id=self.sid, user_id=_ME)

    def job(self, *lines):
        """A clean-up waiting for a choice; ``lines``: (mid, slug[, extra])."""
        jid = str(
            self.ms.fetch_one(
                "INSERT INTO email_cleanup_job (user_id, source_id, kind, state) "
                "VALUES (%s, %s, 'window', 'ready') RETURNING id",
                (_ME, self.sid),
            )["id"]
        )
        for mid, slug, *extra in lines:
            self.ms.execute(
                "INSERT INTO email_cleanup_item (job_id, signal_url, category, extra_labels, "
                "previous_category) VALUES (%s, %s, %s, %s, %s)",
                (jid, self.url(mid), slug, extra, slug),
            )
        return jid

    def apply(self, jid, *actions, **kw):
        ec.approve(
            jid,
            _ME,
            self.sid,
            [{"category": c, "label": lb, "move": mv} for c, lb, mv in actions],
            **kw,
        )
        eo.invalidate_opt_in_cache(self.sid)

    def tick(self):
        ec.run_cleanup_tick(self.source)
        return ec.job_summary(self._job_id(), _ME, self.sid)

    def _job_id(self):
        row = self.ms.fetch_one("SELECT id FROM email_cleanup_job ORDER BY created_at DESC LIMIT 1")
        return str(row["id"])


@pytest.fixture
def world(fresh_db, monkeypatch):
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_MIGRATIONS))
    assert db_migrations.main([]) == 0
    ms = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    config.invalidate_email_taxonomy_cache()
    server = _Server()
    monkeypatch.setattr(
        email_credentials,
        "load_connection",
        lambda user_id, instance: SimpleNamespace(host="h", port=993),
    )
    monkeypatch.setattr(EmailImapSource, "_connect", lambda self, timeout=None: _Client(server))
    monkeypatch.setattr(EmailImapSource, "_connect_writeback", lambda self: _Client(server))
    eo._opt_in_cache.clear()
    yield _World(ms, server)
    config.invalidate_email_taxonomy_cache()


# ---- folders --------------------------------------------------------------


def test_a_label_gets_a_folder_inside_its_category_without_a_question(world):
    world.mail("<a>", _BILLS)
    world.choose("admin/*")
    world.mark("<a>")
    world.sweep()

    assert world.server.places("<a>") == ["Admin/Bills & finance"]
    assert world.folders() == {
        "admin": ("Admin", "made"),
        _BILLS: ("Admin/Bills & finance", "made"),
    }
    world.undo()
    assert world.server.places("<a>") == ["INBOX"]


def test_the_users_own_folder_is_asked_about_and_nothing_is_made_inside_it(world):
    world.server.folders["Admin"] = ()
    world.mail("<a>", "school")
    world.choose("school")
    world.mark("<a>")
    world.sweep()
    world.sweep()

    assert world.folders() == {"admin": ("Admin", "ask")}
    assert "Admin/School" not in world.server.folders
    assert world.server.places("<a>") == ["INBOX"]
    assert world.ledger() == []

    world.answer("admin", "Admin")
    world.sweep()

    assert world.server.places("<a>") == ["Admin/School"]
    assert world.folders()["admin"] == ("Admin", "chosen")


def test_another_name_is_made_and_a_refused_name_waits(world):
    world.server.refuse.add("Updates")
    world.mail("<a>", "updates")
    world.choose("updates")
    world.sweep()

    assert world.folders() == {"updates": ("Updates", "refused")}
    assert world.server.places("<a>") == ["INBOX"]

    world.answer("updates", "News", existing=False)
    world.sweep()

    assert world.server.places("<a>") == ["News"]
    assert world.folders()["updates"] == ("News", "made")


def test_a_lost_connection_while_making_a_folder_stores_nothing(world):
    world.server.lost.add("Offers")
    world.mail("<a>", _BULK)
    world.choose(_BULK)

    assert world.sweep()["failed"] == 1
    assert world.folders() == {}

    world.server.lost.clear()
    world.sweep()
    assert world.server.places("<a>") == ["Offers"]


@pytest.mark.parametrize("labels", [False, True])
def test_waiting_mail_does_not_hold_up_the_rest(world, labels):
    world.server.gmail = labels
    world.server.folders["Offers"] = ()
    for i in range(3):
        world.mail(f"<{i}>", _BULK, age="1 hour")
    world.mail("<u>", "updates")
    world.choose(*([] if labels else [_BULK, "updates"]), labels=labels)

    world.sweep(limit=2)
    world.sweep(limit=2)

    assert world.server.places("<u>") == (["INBOX", "Updates"] if labels else ["Updates"])
    assert world.server.places("<0>") == ["INBOX"]


@pytest.mark.parametrize("existing", [True, False])
def test_a_folder_the_server_marks_as_trash_is_never_used(world, existing):
    world.server.folders["Papierkorb"] = (b"\\Trash",)
    world.mail("<a>", _BULK)
    world.choose(_BULK)
    world.answer(_BULK, "Papierkorb", existing=existing)

    world.sweep()

    assert world.folders()[_BULK] == ("Papierkorb", "refused")
    assert world.server.places("<a>") == ["INBOX"]


def test_keyword_labels_need_no_folder(world):
    world.server.folders["Admin"] = ()
    world.mail("<a>", _BILLS, "school")
    world.choose(labels=True)
    world.sweep()

    assert world.server.flags("<a>") == {"Lumogis_bills_finance", "Lumogis_school"}
    assert world.folders() == {}
    world.undo()
    assert world.server.flags("<a>") == set()


def test_folders_live_in_the_servers_namespace(world):
    world.server.prefix, world.server.delim = "INBOX.", "."
    world.ms.execute(
        "INSERT INTO email_category_taxonomy (user_id, slug, label, enabled, sort) "
        "VALUES (%s, 'school', 'School / St. Mary', TRUE, 0)",
        (_ME,),
    )
    config.invalidate_email_taxonomy_cache()
    world.mail("<a>", "school")
    world.choose("school")
    world.mark("<a>")
    world.sweep()

    assert world.server.places("<a>") == ["INBOX.Admin.School - St- Mary"]


def test_a_server_without_move_loses_no_mail_either_way(world):
    world.server.caps = {"UIDPLUS"}
    world.mail("<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    assert world.server.places("<a>") == ["Offers"]

    world.undo()
    assert world.server.places("<a>") == ["INBOX"]


# ---- filing ---------------------------------------------------------------


def test_offers_go_at_once_and_admin_when_marked_done(world):
    world.mail("<offer>", _BULK)
    world.mail("<bill>", _BILLS, age="30 days")
    world.choose(_BULK, "admin/*", existing=False)
    world.mail("<offer2>", _BULK)
    world.mail("<bill2>", _BILLS)

    world.sweep()
    assert world.server.places("<offer2>") == ["Offers"]
    assert world.server.places("<bill2>") == ["INBOX"]
    assert world.server.places("<offer>") == ["INBOX"]  # older than the choice

    world.mark("<bill>")  # old mail, marked today
    world.sweep()
    assert world.server.places("<bill>") == ["Admin/Bills & finance"]
    assert world.server.places("<bill2>") == ["INBOX"]


def test_whose_done_mark_counts(world):
    for mid in ("<copy>", "<other>", "<back>", "<later>"):
        world.mail(mid, _BILLS)
    world.household_copy("<copy>")
    world.household_copy("<other>")
    world.household_copy("<later>")
    world.choose("admin/*")
    world.mark("<copy>", scope="shared")
    world.mark("<other>", user="u2", scope="shared")
    world.mark("<back>")
    world.ms.execute(
        "DELETE FROM signal_triage WHERE signal_id IN "
        "(SELECT signal_id FROM signals WHERE title = '<back>')"
    )
    world.mark("<later>")
    world.mark("<later>", "needs_you", scope="shared")

    world.sweep()

    assert [world.server.places(m) for m in ("<copy>", "<other>", "<back>", "<later>")] == [
        ["Admin/Bills & finance"],
        ["INBOX"],
        ["INBOX"],
        ["INBOX"],
    ]


def test_after_an_undo_only_a_new_done_files_again(world):
    for mid in ("<a>", "<b>"):
        world.mail(mid, _BILLS)
    world.choose("admin/*")
    world.mark("<a>")
    world.mark("<b>")
    world.sweep()
    world.undo()
    # The mail is new to Lumogis after the undo; <b> was marked before it, on the new card.
    for mid in ("<a>", "<b>"):
        uid = next(m for m in world.server.mail if m["mid"] == mid)["at"]["INBOX"]
        world.ms.execute(
            "UPDATE signals SET url = %s WHERE title = %s", (f"imap://{world.sid}/100/{uid}", mid)
        )
    world.choose("admin/*", existing=False)
    world.ms.execute("UPDATE sources SET organize_since = 'epoch', organize_category_since = '{}'")
    world.sweep()
    assert world.server.places("<a>") == ["INBOX"]

    world.mark("<a>")
    world.sweep()
    assert world.server.places("<a>") == ["Admin/Bills & finance"]
    assert world.server.places("<b>") == ["INBOX"]


def test_an_open_clean_up_blocks_and_a_later_done_beats_a_finished_one(world):
    world.mail("<a>", _BILLS)
    jid = world.job(("<a>", _BILLS))
    world.choose("admin/*")
    world.mark("<a>")
    world.sweep()
    assert world.server.places("<a>") == ["INBOX"]

    world.ms.execute(
        "UPDATE email_cleanup_job SET state = 'done', updated_at = NOW() WHERE id = %s", (jid,)
    )
    world.ms.execute("UPDATE sources SET organize_existing_at = '{}'")
    world.sweep()
    assert world.server.places("<a>") == ["INBOX"]  # marked before the clean-up ended

    world.mark("<a>")
    world.sweep()
    assert world.server.places("<a>") == ["Admin/Bills & finance"]


def test_people_and_unsure_mail_are_never_moved(world):
    world.mail("<p>", "family_personal")
    world.mail("<o>", "other")
    world.choose("family_personal", "family_personal/*")
    world.mark("<p>")
    world.mark("<o>")
    world.sweep()

    assert world.server.places("<p>") == world.server.places("<o>") == ["INBOX"]


def test_a_plain_choice_is_exactly_it_and_a_star_includes_later_labels(world):
    world.mail("<school>", "school")
    world.mail("<bill>", _BILLS)
    world.mail("<plain>", "admin")
    world.choose("school")
    for mid in ("<school>", "<bill>", "<plain>"):
        world.mark(mid)
    world.sweep()
    assert world.server.places("<school>") == ["Admin/School"]
    assert world.server.places("<bill>") == world.server.places("<plain>") == ["INBOX"]

    world.choose("admin/*")
    world.ms.execute(
        "INSERT INTO email_category_taxonomy (user_id, slug, label, enabled, sort) "
        "VALUES (%s, 'taxes', 'Taxes', TRUE, 9)",
        (_ME,),
    )
    config.invalidate_email_taxonomy_cache()
    world.mail("<tax>", "taxes")
    world.mark("<tax>")
    world.sweep()
    assert world.server.places("<tax>") == ["Admin/Taxes"]


def test_remembering_the_admin_line_covers_only_mail_without_a_label(world):
    world.mail("<a>", "admin")
    world.apply(world.job(("<a>", "admin")), ("admin", False, True), remember=True)
    world.tick()
    world.mail("<b>", "admin")
    world.mail("<bill>", _BILLS)
    world.mark("<b>")
    world.mark("<bill>")
    world.sweep()

    assert world.server.places("<b>") == ["Admin"]
    assert world.server.places("<bill>") == ["INBOX"]


def test_a_new_choice_does_not_reach_back_into_an_older_apply_to_existing(world):
    world.choose(_BULK)
    world.mail("<news>", "updates", age="1 minute")
    world.mail("<school>", "school", age="1 minute")
    world.mark("<school>")

    world.choose(_BULK, "updates", "school", existing=False)
    world.sweep()

    assert world.server.places("<news>") == world.server.places("<school>") == ["INBOX"]
    world.mail("<news2>", "updates")
    world.mark("<school>")
    world.sweep()
    assert world.server.places("<news2>") == ["Updates"]
    assert world.server.places("<school>") == ["Admin/School"]


# ---- Gmail labels and undo ------------------------------------------------


def test_gmail_undo_leaves_the_labels_the_user_had(world):
    world.server.gmail = True
    world.server.folders.update({"Admin": (), "Admin/School": ()})
    world.mail("<a>", _BILLS, "school", places=("INBOX", "Admin/School"))
    world.answer("admin", "Admin")
    world.answer("school", "Admin/School")
    world.choose("admin/*", labels=True)
    world.mark("<a>")
    world.sweep()

    assert world.server.places("<a>") == ["Admin/Bills & finance", "Admin/School"]
    assert [(r["op"], r["reverse_token"]["added"]) for r in world.ledger()] == [
        ("label", ["Admin/Bills & finance"]),
        ("move", []),
    ]
    world.undo()
    assert world.server.places("<a>") == ["Admin/School", "INBOX"]


def test_gmail_undo_of_a_move_alone_keeps_a_label_that_was_there(world):
    world.server.gmail = True
    world.server.folders["Offers"] = ()
    world.mail("<a>", _BULK, places=("INBOX", "Offers"))
    world.choose(_BULK)
    world.answer(_BULK, "Offers")
    world.sweep()
    assert world.server.places("<a>") == ["Offers"]

    world.undo()
    assert world.server.places("<a>") == ["INBOX", "Offers"]


def test_a_token_from_an_older_version_still_undoes(world):
    world.server.gmail = True
    world.server.add("<a>", "Lumogis/School")
    world.mail("<b>", "school", places=("INBOX", "Lumogis/School"))
    for op, mid in (("move", "<a>"), ("label", "<b>")):
        world.ms.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
            "reverse_token) VALUES (%s, %s, %s, %s, 'Lumogis/School', jsonb_build_object("
            "'op', %s::text, 'mailbox', 'INBOX', 'message_id', %s::text, "
            "'target', 'Lumogis/School'))",
            (_ME, world.sid, f"imap://{world.sid}/100/{mid}", op, op, mid),
        )
    world.ms.execute("UPDATE sources SET organize_since = NOW()")
    world.undo()

    assert world.server.places("<a>") == world.server.places("<b>") == ["INBOX"]


# ---- clean-up -------------------------------------------------------------


def test_a_clean_up_line_waits_for_its_folder_without_using_tries(world):
    world.server.folders["Offers"] = ()
    world.mail("<a>", _BULK)
    world.mail("<b>", "updates")
    jid = world.job(("<a>", _BULK), ("<b>", "updates"))
    world.apply(jid, (_BULK, False, True), ("updates", False, True))

    for _ in range(5):
        out = world.tick()

    assert (out["state"], out["folders_waiting"], out["not_changed"]) == ("executing", 1, 0)
    assert world.server.places("<b>") == ["Updates"]
    tries = world.ms.fetch_one(
        "SELECT move_tries_left AS n FROM email_cleanup_item WHERE signal_url = %s",
        (world.url("<a>"),),
    )
    assert tries["n"] == 3

    world.answer(_BULK, "Offers")
    out = world.tick()
    assert (out["state"], out["folders_waiting"]) == ("done", 0)
    assert world.server.places("<a>") == ["Offers"]

    ec.undo_job(jid, _ME, world.sid, [])
    world.tick()
    world.tick()
    assert world.server.places("<a>") == world.server.places("<b>") == ["INBOX"]


@pytest.mark.parametrize("gmail", [True, False])
def test_a_question_open_for_seven_days_counts_as_no(world, gmail):
    world.server.gmail = gmail
    world.server.folders["Offers"] = ()
    world.mail("<a>", _BULK)
    world.apply(world.job(("<a>", _BULK)), (_BULK, True, True))
    assert world.tick()["state"] == "executing"

    world.ms.execute("UPDATE email_mailbox_folder SET updated_at = NOW() - INTERVAL '8 days'")
    out = world.tick()

    assert (out["state"], out["not_changed"]) == ("done", 1)
    assert world.server.places("<a>") == ["INBOX"]
    assert bool(world.server.flags("<a>")) is not gmail  # a keyword needs no folder


def test_relabelling_keeps_the_old_label_while_the_new_folder_waits(world):
    world.server.gmail = True
    world.mail("<a>", _BILLS)
    world.apply(world.job(("<a>", _BILLS)), (_BILLS, True, False))
    world.tick()
    world.server.folders["Offers"] = ()
    jid = world.job(("<a>", _BULK))
    world.apply(jid, (_BULK, True, False))

    assert world.tick()["state"] == "executing"
    assert world.server.places("<a>") == ["Admin/Bills & finance", "INBOX"]

    world.answer(_BULK, "Offers")
    assert world.tick()["state"] == "done"
    assert world.server.places("<a>") == ["INBOX", "Offers"]


def test_only_changed_extra_labels_are_relabelled_and_people_are_never_moved(world):
    world.server.gmail = True
    world.mail("<a>", _BILLS)
    world.mail("<p>", "family_personal")
    world.apply(world.job(("<a>", _BILLS)), (_BILLS, True, False))
    world.tick()
    jid = world.job(("<a>", _BILLS, "school"), ("<p>", "family_personal"))
    world.apply(jid, (_BILLS, True, False), ("family_personal", False, True))
    proposals = {p["category"]: p for p in ec.job_summary(jid, _ME, world.sid)["proposals"]}
    world.tick()

    assert world.server.places("<a>") == ["Admin/Bills & finance", "Admin/School", "INBOX"]
    assert world.server.places("<p>") == ["INBOX"]
    assert (proposals["family_personal"]["can_move"], proposals[_BILLS]["top_category"]) == (
        False,
        "admin",
    )
    assert proposals[_BILLS]["top_category_label"] == "Admin"


# ---- old folders ----------------------------------------------------------


def _old(world, mid, slug="school"):
    """A mail an earlier version moved to Lumogis/School."""
    url = world.mail(mid, slug, places=("Lumogis/School",))
    url = url.rsplit("/", 1)[0] + f"/{len(world.server.mail)}"
    world.ms.execute("UPDATE signals SET url = %s WHERE title = %s", (url, mid))
    world.ms.execute(
        "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
        "reverse_token) VALUES (%s, %s, %s, 'move', 'Lumogis/School', jsonb_build_object("
        "'op', 'move', 'mailbox', 'INBOX', 'message_id', %s::text, "
        "'target', 'Lumogis/School'))",
        (_ME, world.sid, url, mid),
    )


def _status(world):
    out = routes.get_email_organize(world.sid, _USER)
    return out["old_folder_mails"], out["old_folder_moving"]


def test_old_folders_move_when_asked_also_without_sorting_and_undo_still_works(world):
    _old(world, "<a>")
    _old(world, "<gone>")
    _old(world, "<p>", "family_personal")
    world.server.mail[1]["at"].clear()  # the user deleted it
    assert _status(world) == (2, False)
    fm._run_organize_tick(world.source)
    assert world.server.places("<a>") == ["Lumogis/School"]  # nothing before the yes

    routes.move_old_email_folders(world.sid, _USER)
    assert _status(world) == (2, True)
    fm._run_organize_tick(world.source)

    assert world.server.places("<a>") == ["Admin/School"]
    assert world.server.places("<p>") == ["Lumogis/School"]
    assert _status(world) == (1, False)
    moved = world.ledger()[0]
    assert (moved["target"], moved["reverse_token"]["mailbox"]) == ("Admin/School", "INBOX")

    world.ms.execute("UPDATE sources SET organize_since = NOW()")
    world.undo()
    assert world.server.places("<a>") == world.server.places("<p>") == ["INBOX"]


def test_a_move_broken_off_after_the_mail_went_only_corrects_the_row(world):
    _old(world, "<a>")
    world.server.folders["Admin/School"] = ()
    world.answer("school", "Admin/School")
    mail = world.server.mail[0]
    mail["at"].clear()
    world.server.put(mail, "Admin/School")

    routes.move_old_email_folders(world.sid, _USER)
    fm._run_organize_tick(world.source)

    assert world.ledger()[0]["target"] == "Admin/School"
    world.ms.execute("UPDATE sources SET organize_since = NOW()")
    world.undo()
    assert world.server.places("<a>") == ["INBOX"]


def test_three_failures_in_a_row_stop_in_front_of_them_and_cannot_hold_the_rest(world):
    for mid in ("<a>", "<x>", "<y>", "<z>", "<b>"):
        _old(world, mid)
    for mail in world.server.mail[1:4]:
        mail["at"].clear()
    routes.move_old_email_folders(world.sid, _USER)

    fm._run_organize_tick(world.source)
    assert world.server.places("<a>") == ["Admin/School"]
    assert world.server.places("<b>") == ["Lumogis/School"]

    for _ in range(3):
        fm._run_organize_tick(world.source)
    assert world.server.places("<b>") == ["Admin/School"]
    assert _status(world) == (3, False)


def test_old_mail_waits_with_its_folder(world):
    world.server.folders["Admin"] = ()
    _old(world, "<a>")
    routes.move_old_email_folders(world.sid, _USER)
    fm._run_organize_tick(world.source)

    assert world.server.places("<a>") == ["Lumogis/School"]
    assert _status(world) == (1, False)


def test_gmail_old_folders_move_their_labels_in_the_ledger(world):
    world.server.gmail = True
    _old(world, "<a>")
    url = world.url("<a>")
    world.ms.execute(
        "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
        "label_kind, reverse_token) VALUES (%s, %s, %s, 'label', 'Lumogis/School', 'gmail', "
        "jsonb_build_object('op', 'label', 'mailbox', 'INBOX', 'message_id', '<a>', "
        "'target', 'Lumogis/School'))",
        (_ME, world.sid, url),
    )
    routes.move_old_email_folders(world.sid, _USER)
    fm._run_organize_tick(world.source)

    assert world.server.places("<a>") == ["Admin/School"]
    assert [r["target"] for r in world.ledger()] == ["Admin/School", "Admin/School"]
    world.ms.execute("UPDATE sources SET organize_since = NOW()")
    world.undo()
    assert world.server.places("<a>") == ["INBOX"]


# ---- routes ---------------------------------------------------------------


def _status_of(call, *args):
    with pytest.raises(HTTPException) as exc:
        call(*args)
    return exc.value.status_code, exc.value.detail["code"]


def test_folder_routes(world, monkeypatch):
    routes._email_organize_limiter._store.clear()
    world.server.folders.update(
        {"Family": (), "Spam": (), "Old": (b"\\Noselect",), "Sent": (b"\\Sent",)}
    )
    assert routes.get_email_folders_available(world.sid, _USER) == {"folders": ["Family"]}
    assert world.answer("other", " Family ") == {
        "slug": "family_personal",
        "path": "Family",
        "status": "chosen",
    }
    assert routes.get_email_folders(world.sid, _USER)["folders"][0]["path"] == "Family"

    for bad in ("", "inbox", "Trash", "INBOX.Junk", "a\nb", "x" * 256):
        assert _status_of(world.answer, "school", bad) == (422, "bad_folder")
    assert _status_of(world.answer, "nope", "A") == (404, "not_found")

    stranger = UserContext(user_id="u2")
    choice = routes.EmailFolderChoice(path="A", existing=True)
    for call in (
        lambda: routes.get_email_folders(world.sid, stranger),
        lambda: routes.get_email_folders_available(world.sid, stranger),
        lambda: routes.set_email_folder(world.sid, "school", choice, stranger),
        lambda: routes.move_old_email_folders(world.sid, stranger),
    ):
        assert _status_of(call) == (404, "not_found")

    def down(self, timeout=None):
        raise OSError("down")

    monkeypatch.setattr(EmailImapSource, "_connect", down)
    assert _status_of(routes.get_email_folders_available, world.sid, _USER) == (
        503,
        "mailbox_unreachable",
    )


# ---- undo, waiting mail and choices made in between -----------------------


def _asked(world):
    return world.ms.fetch_one(
        "SELECT organize_undo_scope AS scope, organize_rehome_after AS after FROM sources"
    )


def test_undo_works_in_a_mailbox_that_never_had_sorting_on(world):
    world.mail("<a>", _BULK)
    world.apply(world.job(("<a>", _BULK)), (_BULK, False, True))
    world.tick()
    _old(world, "<old>")
    routes.undo_email_organize(world.sid, routes.EmailOrganizeUndo(scope="all"), _USER)
    routes.move_old_email_folders(world.sid, _USER)

    for _ in range(3):
        fm._run_organize_tick(world.source)

    assert world.server.places("<a>") == world.server.places("<old>") == ["INBOX"]
    assert dict(_asked(world)) == {"scope": None, "after": None}


def test_nothing_is_filed_in_the_check_that_undoes(world):
    world.choose(_BULK, labels=True)
    world.mail("<a>", _BULK)
    world.sweep()
    routes.undo_email_organize(world.sid, routes.EmailOrganizeUndo(scope="folder"), _USER)
    world.mail("<b>", _BULK)

    fm._run_organize_tick(world.source)

    assert world.server.places("<a>") == ["INBOX"]
    assert world.server.flags("<b>") == set()  # labelling stays on, from the next check


@pytest.mark.parametrize("block", ["undo", "clean-up undo", "hidden"])
def test_old_folders_are_left_alone(world, block):
    _old(world, "<a>")
    routes.move_old_email_folders(world.sid, _USER)
    if block == "undo":
        world.ms.execute("UPDATE sources SET organize_undo_scope = 'all'")
    elif block == "clean-up undo":
        jid = world.job()
        world.ms.execute("UPDATE email_cleanup_job SET state = 'undoing' WHERE id = %s", (jid,))
    else:
        world.ms.execute("UPDATE signals SET sender_hidden = TRUE")

    eo.rehome_tick(source_id=world.sid, user_id=_ME)

    assert world.server.places("<a>") == ["Lumogis/School"]


def test_old_mail_in_the_folder_the_user_chose_is_not_counted(world):
    world.server.folders["Lumogis/School"] = ()
    _old(world, "<a>")
    world.answer("school", "Lumogis/School")
    routes.move_old_email_folders(world.sid, _USER)
    fm._run_organize_tick(world.source)

    assert _status(world) == (0, False)


def test_a_choice_with_no_start_of_its_own_keeps_the_mailboxes_start(world):
    world.choose(labels=["admin/*"])
    world.choose(labels=["admin/*", "school"], existing=False)
    world.mail("<a>", "school", age="1 hour")

    world.sweep()

    assert world.server.flags("<a>") == {"Lumogis_school"}


@pytest.mark.parametrize("slug", [_BULK, _BILLS])
def test_mail_gone_from_the_inbox_cannot_hold_up_the_rest_for_good(world, slug):
    world.choose(_BULK, "admin/*")
    world.mail("<kept>", slug, age="1 hour")
    world.mark("<kept>")
    for i in range(3):
        world.mail(f"<gone{i}>", slug)
        world.mark(f"<gone{i}>")
    for mail in world.server.mail[1:]:
        mail["at"].clear()
    if slug == _BULK:  # oldest first would take these
        world.ms.execute(
            "UPDATE signals SET created_at = NOW() - INTERVAL '2 days' WHERE title <> '<kept>'"
        )

    for _ in range(100):
        world.sweep(limit=3)
        if world.server.places("<kept>") != ["INBOX"]:
            break

    assert world.server.places("<kept>") != ["INBOX"]


def test_undo_takes_off_a_keyword_written_before_the_ledger_failed(world, monkeypatch):
    world.mail("<a>", _BULK)
    world.choose(labels=True)
    real, failed = world.ms.execute, []

    def execute(query, params=None):
        if "INSERT INTO email_organize_log" in query and not failed:
            failed.append(True)
            raise RuntimeError("database gone for a moment")
        return real(query, params)

    monkeypatch.setattr(world.ms, "execute", execute)
    world.sweep()
    world.sweep()
    world.undo()

    assert world.server.flags("<a>") == set()


def test_a_question_older_than_a_week_gets_a_new_week_when_a_clean_up_is_approved(world):
    world.server.folders["Offers"] = ()
    world.mail("<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    world.ms.execute("UPDATE email_mailbox_folder SET updated_at = NOW() - INTERVAL '8 days'")
    world.choose()
    world.mail("<b>", _BULK)

    world.apply(world.job(("<b>", _BULK)), (_BULK, False, True))

    assert world.tick()["state"] == "executing"


@pytest.mark.parametrize("call", ["folder_exists", "create_folder"])
def test_a_folder_chosen_while_the_check_runs_stands(world, monkeypatch, call):
    if call == "folder_exists":
        world.server.folders["Offers"] = ()
    world.mail("<a>", _BULK)
    world.choose(_BULK)
    real = getattr(_Client, call)

    def meanwhile(self, name):
        if name == "Offers":
            world.answer(_BULK, "Deals", existing=False)
        return real(self, name)

    monkeypatch.setattr(_Client, call, meanwhile)
    world.sweep()

    assert world.folders()[_BULK] == ("Deals", "made")
    assert world.server.places("<a>") == ["Deals"]


def test_a_clean_up_approved_by_an_earlier_version_does_not_move_people(world):
    world.server.gmail = True
    world.mail("<p>", "family_personal")
    jid = world.job(("<p>", "family_personal"))
    world.apply(jid, ("family_personal", True, False))
    world.ms.execute("UPDATE email_cleanup_item SET move_tries_left = 3")

    out = world.tick()

    assert (out["state"], out["not_changed"]) == ("done", 0)
    assert "INBOX" in world.server.places("<p>")


# ---- new mail is filed once -----------------------------------------------


@pytest.mark.parametrize("mode", ["imap_metadata", "imap_full_ingest"])
def test_a_new_mail_is_filed_once_in_the_check_that_brought_it(world, monkeypatch, mode):
    monkeypatch.setenv("EMAIL_FULL_INGEST_ENABLED", "true")
    monkeypatch.setattr(signal_processor, "_call_llm", lambda *a, **k: {})
    monkeypatch.setattr("services.ingest.ingest_external_document", lambda **kw: None)
    moved: list[str] = []
    real = _Client.move

    def move(self, uids, target):
        moved.append(target)
        real(self, uids, target)

    monkeypatch.setattr(_Client, "move", move)
    world.choose(_BULK, labels=True, existing=False)
    world.ms.execute("UPDATE sources SET extraction_method = %s", (mode,))
    world.source = fm._row_to_source(world.ms.fetch_one("SELECT * FROM sources"))
    world.server.add("<new>")

    eo._opt_in_cache.clear()
    fm._poll_email_dispatch(world.source)

    assert moved == ["Offers"]
    assert world.server.places("<new>") == ["Offers"]
    assert world.server.flags("<new>") == {"Lumogis_promotional_bulk"}
    assert sorted(r["op"] for r in world.ledger()) == ["label", "move"]

    # Storing a mail doesn't touch the mailbox: only the sweep files.
    world.server.add("<next>")
    raw = EmailImapSource(world.source).poll(since="100:0")[-1]
    opened: list[int] = []

    def connect(self, timeout=None):
        opened.append(1)
        return _Client(world.server)

    monkeypatch.setattr(EmailImapSource, "_connect", connect)
    monkeypatch.setattr(EmailImapSource, "_connect_writeback", connect)
    # A job started here would file the mail beside the sweep, and so twice.
    fired: list[str] = []
    monkeypatch.setattr(hooks, "fire_background", lambda event, **kw: fired.append(event))
    signal_processor.process_signal(raw, user_id=_ME)
    assert set(fired) <= {signal_processor.Event.SIGNAL_RECEIVED}
    assert opened == []
    assert world.server.places("<next>") == ["INBOX"]


def test_new_mail_does_not_wait_behind_older_mail(world):
    for i in range(30):
        world.mail(f"<old{i}>", _BULK, age="2 days")
    world.mail("<new>", _BULK)
    world.choose(_BULK)
    world.ms.execute("UPDATE sources SET organize_category_since = '{}'")  # the old ones too

    world.sweep(limit=2)

    assert world.server.places("<new>") == ["Offers"]
    assert len(world.ledger()) == 2  # the rest of the check's room still goes to old mail


def test_two_copies_with_a_line_each_are_both_put_back(world):
    world.mail("<a>", _BULK)
    world.mail("<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    assert len(world.ledger()) == 2

    routes.undo_email_organize(world.sid, routes.EmailOrganizeUndo(scope="all"), _USER)
    out = eo.undo_tick(source_id=world.sid, user_id=_ME)

    assert (out["reversed"], out["failed"]) == (2, 0)
    assert world.server.places("<a>") == ["INBOX", "INBOX"]
    assert world.ledger() == []


def test_undo_without_the_mail_or_the_folder_it_came_from_says_so(world):
    world.server.folders["Offers"] = ()
    with pytest.raises(PermanentActionError) as exc:
        EmailImapSource(world.source).reverse_writeback(
            op="move", message_id="<gone>", mailbox="Old folder", target="Offers"
        )
    assert exc.value.code == "reverse_not_found"


@pytest.mark.parametrize("text", [None, "Full price today, sorry."])
def test_a_mail_that_is_twice_in_its_folder_can_be_opened(world, text):
    world.server.add("<a>", "Offers")
    world.server.add("<a>", "Offers")
    if text:
        world.server.mail[-1]["text"] = text

    got = EmailImapSource(world.source).fetch_body_bounded(
        uid=999, message_id="<a>", folder_hint="Offers"
    )

    assert got.reason == ("ambiguous" if text else "ok")


def test_when_two_cannot_be_compared_no_other_folder_is_read(world, monkeypatch):
    for folder in ("Offers", "Offers", "Updates"):
        world.server.add("<a>", folder)
    real = _Client.fetch

    def fetch(self, uids, keys):
        if keys == ["RFC822.SIZE"]:
            raise imaplib.IMAP4.error("NO")
        return real(self, uids, keys)

    monkeypatch.setattr(_Client, "fetch", fetch)
    with pytest.raises(AttachmentFetchError) as exc:
        EmailImapSource(world.source).fetch_attachment_parts(
            uid=999, part_indexes=[1], message_id="<a>", folder_hint="Offers"
        )
    assert exc.value.code == "imap_unreachable"


def test_undoing_a_star_does_not_touch_a_copy(world):
    for _ in range(2):
        world.server.add("<a>")
        world.server.mail[-1]["flags"] = {"\\Flagged"}

    with pytest.raises(PermanentActionError) as exc:
        EmailImapSource(world.source).reverse_writeback(
            op="flag", message_id="<a>", mailbox="INBOX", flag="\\Flagged"
        )
    assert exc.value.code == "reverse_ambiguous"
    assert [m["flags"] for m in world.server.mail] == [{"\\Flagged"}] * 2


def test_two_drafts_that_are_the_same_are_both_kept(world):
    world.server.add("<a>", "Drafts")
    world.server.add("<a>", "Drafts")

    with pytest.raises(PermanentActionError) as exc:
        EmailImapSource(world.source).delete_from_drafts("Drafts", "<a>")

    assert exc.value.code == "reverse_ambiguous"
    assert world.server.places("<a>") == ["Drafts", "Drafts"]


def test_the_spam_folder_says_how_many_mails_it_holds(world):
    assert ec.spam_folder_count(world.sid, _ME) == {"spam_count": 0, "trash_available": True}
    world.server.folders["Junk"] = (b"\\Junk",)
    for i in range(3):
        world.server.add(f"<{i}>", "Junk")
    assert ec.spam_folder_count(world.sid, _ME) == {"spam_count": 3, "trash_available": True}
