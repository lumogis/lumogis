# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Four faults in receiving mail.

A mail that can't be saved is tried again; a server that stops answering ends the check;
text that can't be read holds the position; a reply to a filed mail keeps its thread.
The IMAP client, the server socket and the database are stood in for, the loops are real.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
import ssl
import sys
import threading
import types

import imapclient.tls  # noqa: F401  (stays loaded when a test fakes `imapclient`)
import psycopg2
import pytest
from actions.handlers import smtp_send
from adapters import email_imap_source as eis
from adapters.email_smtp_sender import SendResult
from adapters.email_smtp_sender import SmtpSender
from signals import feed_monitor as fm
from tests.test_email_poll_renumbered import _Client
from tests.test_email_poll_renumbered import _Mail
from tests.test_email_poll_renumbered import _url

import config
from services import email_cleanup as ec
from services import imap_transport
from services import signal_processor as sp

_REAL_CLEANUP_TICK = fm._run_cleanup_tick

# ---- a mail that can't be saved -------------------------------------------


class _Db:
    """The metadata store as ``_persist`` sees it: INSERTs, some of which fail."""

    def __init__(self):
        self.rows: list[str] = []
        self.failures: dict[str, Exception] = {}

    def execute(self, q, params=None):
        if q.startswith("INSERT INTO signals"):
            url = params[4]
            if url in self.failures:
                raise self.failures.pop(url)
            self.rows.append(url)


@pytest.fixture
def db(monkeypatch):
    store = _Db()
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    return store


def _saving(db, monkeypatch, method, cursor="200:40"):
    m = _Mail(monkeypatch, method, cursor)
    m.stored = db.rows
    monkeypatch.setattr(fm, "process_signal", lambda raw, user_id=None: sp._persist(raw))
    monkeypatch.setattr(fm, "_stored_as_hidden", lambda user_id, url, signal: True)
    return m


@pytest.mark.parametrize("method", ["imap_metadata", "imap_full_ingest"])
def test_a_mail_the_database_could_not_take_is_tried_again(db, monkeypatch, method):
    m = _saving(db, monkeypatch, method)
    for uid in (41, 42):
        m.client.arrive(uid)
    db.failures = {_url(41): psycopg2.OperationalError("database down")}
    m.check()
    assert (db.rows, m.cursor) == ([], "200:40")

    m.check()
    assert (db.rows, m.cursor) == ([_url(41), _url(42)], "200:42")


@pytest.mark.parametrize("method", ["imap_metadata", "imap_full_ingest"])
@pytest.mark.parametrize(
    "error", [psycopg2.DataError, psycopg2.IntegrityError, ValueError], ids=lambda e: e.__name__
)
def test_a_mail_that_can_never_be_saved_is_passed_over(db, monkeypatch, method, error):
    m = _saving(db, monkeypatch, method)
    for uid in (41, 42):
        m.client.arrive(uid)
    db.failures = {_url(41): error("this mail")}
    m.check()
    assert (db.rows, m.cursor) == ([_url(42)], "200:42")


def test_a_feed_entry_that_cannot_be_saved_behaves_as_before(db):
    entry = eis.Signal(
        signal_id="s1",
        source_id="src-rss",
        title="t",
        url="https://example.com/a",
        published_at=None,
        content_summary="",
        raw_content="",
        entities=[],
        topics=[],
        importance_score=0.0,
        relevance_score=0.0,
        notified=False,
        created_at=dt.datetime.now(dt.timezone.utc),
        user_id="u1",
        source_type="rss",
    )
    db.failures = {entry.url: psycopg2.OperationalError("database down")}
    sp._persist(entry)  # logged, not raised


def test_the_import_of_older_mail_stops_before_a_mail_that_was_not_saved(db, monkeypatch):
    m = _saving(db, monkeypatch, "imap_metadata")
    kept: list[int] = []
    monkeypatch.setattr(fm, "_persist_backfill_cursor", lambda sid, uid: kept.append(uid))
    signals = [_raw(5), _raw(6)]
    adapter = types.SimpleNamespace(backfill_slice=lambda **kw: (200, signals, 6, False))
    imp = {"import_since": dt.date(2026, 1, 1), "backfill_max_uid": 10, "backfill_cursor": 4}
    db.failures = {_url(6): psycopg2.OperationalError("database down")}
    fm._run_backfill_slice(m.source, adapter, imp)
    assert (db.rows, kept) == ([_url(5)], [5])


def test_a_cleanup_reading_stops_before_a_mail_that_was_not_saved(db, monkeypatch):
    signals = [_raw(5)]
    adapter = types.SimpleNamespace(backfill_slice=lambda **kw: (200, signals, 5, False))
    monkeypatch.setattr(ec.eo, "_adapter_for", lambda sid, uid: adapter)
    monkeypatch.setattr(ec.eo, "came_back", lambda *a: False)
    monkeypatch.setattr(ec, "_known_mail", lambda ms, url, user_id: None)
    monkeypatch.setattr("services.email_taxonomy.enabled_slugs", lambda user_id: set())
    monkeypatch.setattr(sp, "_load_profile", lambda user_id: None)
    monkeypatch.setattr(sp, "mailbox_removed", lambda sid: False)
    monkeypatch.setattr(sp, "process_signal", lambda raw, user_id=None: sp._persist(raw))
    written: list = []
    db_execute = db.execute

    def execute(q, params=None):
        if q.startswith("UPDATE email_cleanup_job"):
            written.append(params)
        db_execute(q, params)

    monkeypatch.setattr(db, "execute", execute)
    db.failures = {_url(5): psycopg2.OperationalError("database down")}
    job = {
        "id": "job-1",
        "window_start": None,
        "window_end": None,
        "backfill_cursor": 4,
        "backfill_max_uid": 10,
        "backfill_uidvalidity": 200,
    }
    source = types.SimpleNamespace(id="src-1", user_id="u1")
    assert ec._run_window_backfill(db, source, job) == {"scanned": 0}
    assert written[0][0] == 4  # the cursor stays before mail 5


def _raw(uid):
    adapter = eis.EmailImapSource.__new__(eis.EmailImapSource)
    adapter.source = types.SimpleNamespace(id="src-1", user_id="u1")
    return adapter._build_signal(uid, 200, {"From": "a@example.com", "Subject": f"m{uid}"})


def test_a_nul_character_in_a_header_is_removed():
    adapter = eis.EmailImapSource.__new__(eis.EmailImapSource)
    block = b"Subject: he\x00llo\r\nFrom: a\x00@example.com\r\n\r\n"
    headers = adapter._parse_headers({eis._HEADER_RESP_KEY: block})
    assert headers == {"Subject": "hello", "From": "a@example.com"}


# ---- a server that stops answering ----------------------------------------


class _Conn:
    def __init__(self, port=993, use_ssl=True, host="127.0.0.1"):
        self.host, self.port, self.use_ssl = host, port, use_ssl
        self.username, self.password = "me@example.com", "app-pw"
        self.auth_type, self.oauth_access_token = "app_password", None


@pytest.fixture
def direct(monkeypatch):
    monkeypatch.delenv("LUMOGIS_IMAP_EGRESS_PROXY", raising=False)
    monkeypatch.setattr(
        "services.email_credentials.revalidate_imap_host",
        lambda h, require_loopback=False: None,
    )


@pytest.mark.parametrize("given,used", [(None, 120), (7, 7)])
def test_connect_gives_the_library_a_time_limit(direct, monkeypatch, given, used):
    seen: list = []

    class _Fake:
        def __init__(self, host, port=None, ssl=None, timeout=None):
            seen.append(timeout)

        def login(self, u, p):
            pass

    fake = types.ModuleType("imapclient")
    fake.IMAPClient = _Fake
    monkeypatch.setitem(sys.modules, "imapclient", fake)
    imap_transport.connect(_Conn(), timeout=given)
    assert seen == [used]


@pytest.mark.parametrize("given,used", [(None, 120), (7, 7)])
def test_connect_through_the_proxy_has_a_time_limit(monkeypatch, given, used):
    monkeypatch.setenv("LUMOGIS_IMAP_EGRESS_PROXY", "egress-proxy:3128")
    seen: list = []

    def via_proxy(conn, proxy, timeout):
        seen.append(timeout)
        return types.SimpleNamespace(login=lambda u, p: None)

    monkeypatch.setattr(imap_transport, "_connect_via_proxy", via_proxy)
    imap_transport.connect(_Conn(host="imap.example.com"), timeout=given)
    assert seen == [used]


@pytest.fixture(scope="module")
def server_tls(tmp_path_factory):
    """A server context with a certificate made here, signed by itself."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec as curves
    from cryptography.x509.oid import NameOID

    key = curves.generate_private_key(curves.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path_factory.mktemp("tls") / "server.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + cert.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    return context


@pytest.fixture
def silent_server(direct, monkeypatch, server_tls):
    """A local server that accepts and then says nothing, at the stage asked for."""
    monkeypatch.setattr(imap_transport, "_DEFAULT_TIMEOUT_SECONDS", 0.5)

    def unchecked(sock, context, host):  # the test is about time limits, not certificates
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context.wrap_socket(sock, server_hostname=host)

    monkeypatch.setattr("imapclient.tls.wrap_socket", unchecked)
    done = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))
    stages: list[str] = []

    def serve():
        conn, _ = listener.accept()
        try:
            if stages[0] != "connection":
                conn = server_tls.wrap_socket(conn, server_side=True)
                if stages[0] == "greeting":
                    conn.sendall(b"* OK ready\r\n")
            done.wait(20)
        except OSError:
            pass
        finally:
            conn.close()

    def start(stage):
        stages.append(stage)
        threading.Thread(target=serve, daemon=True).start()
        return listener.getsockname()[1]

    yield start
    done.set()
    listener.close()


@pytest.mark.parametrize("stage", ["connection", "handshake", "greeting"])
def test_a_server_that_stops_answering_ends_the_connect(silent_server, stage):
    conn = _Conn(port=silent_server(stage))
    outcome: list = []

    def connect():
        try:
            imap_transport.connect(conn)
        except Exception as exc:  # noqa: BLE001 - handed to the test
            outcome.append(exc)

    thread = threading.Thread(target=connect, daemon=True)
    thread.start()
    thread.join(8)
    assert not thread.is_alive(), "the connect waits for ever"
    assert outcome and "timed out" in str(outcome[0])


# ---- text that can't be read -----------------------------------------------


class _Bodies(_Client):
    """``broken`` numbers fail every fetch they are in; ``drops`` makes every one fail."""

    def __init__(self):
        super().__init__()
        self.broken: set[int] = set()
        self.drops = False
        self.body_fetches: list[list[int]] = []

    def fetch(self, uids, keys):
        if keys != ["BODY.PEEK[]"]:
            return super().fetch(uids, keys)
        self.body_fetches.append(list(uids))
        if self.drops or self.broken & set(uids):
            raise OSError("connection reset")
        return {u: {b"BODY[]": f"Subject: m{u}\r\n\r\ntext {u}\r\n".encode()} for u in uids}


@pytest.fixture
def full(monkeypatch):
    m = _Mail(monkeypatch, "imap_full_ingest", "200:40")
    m.client = _Bodies()
    m.text: dict[int, str] = {}
    m.health = []

    def process(raw, user_id=None):
        m.stored.append(raw.url)
        m.text[fm._email_uid_from_url(raw.url)] = raw.raw_content.strip()

    monkeypatch.setattr(fm, "process_signal", process)
    monkeypatch.setattr(fm, "_stored_as_hidden", lambda user_id, url, signal: True)
    monkeypatch.setattr(
        fm,
        "_record_poll_health",
        lambda sid, ok, error_code=None: m.health.append(None if ok else error_code),
    )
    monkeypatch.setattr(
        fm,
        "_record_connect_outcome",
        lambda sid, exc: fm._record_poll_health(
            sid, ok=exc is None or fm._classify_connect_failure(exc) is None
        ),
    )
    return m


def _arrive(m, first, last):
    for uid in range(first, last + 1):
        m.client.arrive(uid)


def test_more_mail_than_one_group_all_get_their_text_in_one_check(full):
    _arrive(full, 41, 160)
    full.check()
    assert full.cursor == "200:160"
    assert full.text == {u: f"text {u}" for u in range(41, 161)}


def test_a_mail_that_breaks_every_fetch_is_passed_on_without_text(full):
    _arrive(full, 41, 45)
    full.client.broken = {43}
    full.check()
    assert full.cursor == "200:45"
    assert full.text == {41: "text 41", 42: "text 42", 43: "", 44: "text 44", 45: "text 45"}
    assert full.health[-1] is None


def test_an_unreadable_newest_mail_is_held_until_a_newer_one_can_be_read(full):
    _arrive(full, 41, 43)
    full.client.broken = {43}
    full.check()
    assert (full.cursor, sorted(full.text)) == ("200:42", [41, 42])
    assert full.health[-1] == "network"

    _arrive(full, 44, 44)
    full.check()
    assert full.cursor == "200:44"
    assert (full.text[43], full.text[44]) == ("", "text 44")
    assert full.health[-1] is None


def _fail_first(client, failures):
    """``uid -> errors``: each body fetch that holds the mail raises the next one."""
    fetch = client.fetch

    def flaky(uids, keys):
        if keys == ["BODY.PEEK[]"]:
            for uid in uids:
                if failures.get(uid):
                    raise failures[uid].pop(0)
        return fetch(uids, keys)

    client.fetch = flaky


def test_a_held_mail_is_fetched_once_more_before_it_is_given_up(full):
    _arrive(full, 41, 45)
    _fail_first(full.client, {43: [OSError("reset"), OSError("reset")]})
    full.check()
    assert full.cursor == "200:45"
    assert full.text == {u: f"text {u}" for u in range(41, 46)}


def test_a_held_mail_in_an_earlier_group_is_fetched_once_more(full):
    _arrive(full, 41, 100)
    _fail_first(full.client, {90: [OSError("reset"), OSError("reset")]})
    full.check()
    assert full.cursor == "200:100"
    assert full.text[90] == "text 90"


def test_a_connection_lost_at_the_second_fetch_stops_before_the_mail(full):
    _arrive(full, 41, 45)
    lost = eis.ImapConnectError("network", "refused")
    _fail_first(full.client, {43: [OSError("reset"), OSError("reset"), lost]})
    full.check()
    assert (full.cursor, sorted(full.text)) == ("200:42", [41, 42])
    assert full.health[-1] == "network"


def test_a_connection_lost_at_a_later_second_fetch_stops_before_the_first_that_failed(full):
    _arrive(full, 41, 45)
    lost = eis.ImapConnectError("network", "refused")
    # 42: the group, alone, then again. 43: alone, then the connection is gone.
    _fail_first(
        full.client,
        {42: [OSError("reset"), OSError("reset"), OSError("reset")], 43: [OSError("reset"), lost]},
    )
    full.check()
    assert (full.cursor, sorted(full.text)) == ("200:41", [41])
    assert full.health[-1] == "network"

    full.check()
    assert full.cursor == "200:45"
    assert full.text == {u: f"text {u}" for u in range(41, 46)}


def test_when_every_fetch_drops_nothing_is_passed_and_the_mailbox_shows_it(full):
    _arrive(full, 41, 160)
    full.client.drops = True
    for _check in range(3):
        full.check()
        assert (full.cursor, full.text, full.health[-1]) == ("200:40", {}, "network")
    assert len(full.client.body_fetches) == 3 * 4  # one group, then three mails


@pytest.mark.parametrize(
    "error,code",
    [
        (eis.ImapConnectError("network", "refused"), "network"),
        (eis.EgressBlockedError(host="imap.example.com", port=993, message="no"), "egress_blocked"),
    ],
    ids=["refused", "blocked"],
)
def test_a_failed_connection_between_groups_stops_the_reading(full, monkeypatch, error, code):
    _arrive(full, 41, 160)
    read = eis.EmailImapSource.fetch_bodies_and_attachments
    calls: list = []

    def fetch(adapter, uids):
        calls.append(uids)
        if len(calls) > 1:
            raise error
        return read(adapter, uids)

    monkeypatch.setattr(eis.EmailImapSource, "fetch_bodies_and_attachments", fetch)
    full.check()
    assert len(calls) == 2  # no mail by mail after that
    assert (full.cursor, len(full.text), full.health[-1]) == ("200:90", 50, code)

    monkeypatch.setattr(eis.EmailImapSource, "fetch_bodies_and_attachments", read)
    full.check()
    assert full.cursor == "200:160"
    assert full.text == {u: f"text {u}" for u in range(41, 161)}
    assert full.health[-1] is None


# ---- a clean-up in the same check -------------------------------------------


def _cleanup(monkeypatch, state):
    """The real clean-up tick on a job in ``state``."""
    job = {
        "id": "job-1",
        "kind": "window",
        "state": state,
        "window_start": None,
        "window_end": None,
        "backfill_cursor": 0,
        "backfill_max_uid": 100,
        "backfill_uidvalidity": 200,
    }
    monkeypatch.setattr(fm, "_run_cleanup_tick", _REAL_CLEANUP_TICK)
    monkeypatch.setattr(ec, "_active_job", lambda ms, source_id: job)
    store = types.SimpleNamespace(execute=lambda *a: None)
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)


def _fails(*args, **kwargs):
    raise OSError("down")


@pytest.mark.parametrize("fault", [None, "text", "came_back", "process_signal"])
@pytest.mark.parametrize("state", ["backfilling", "undoing"])
def test_a_cleanup_stores_old_mail_only_after_a_complete_check(full, monkeypatch, fault, state):
    ran: list[str] = []
    _cleanup(monkeypatch, state)
    monkeypatch.setattr(ec, "_run_window_backfill", lambda *a: ran.append("backfilling"))
    monkeypatch.setattr(ec, "_run_undo", lambda *a: ran.append("undoing"))
    _arrive(full, 41, 43)
    if fault == "text":
        full.client.broken = {43}
    elif fault:
        monkeypatch.setattr(fm, "_came_back" if fault == "came_back" else fault, _fails)
    full.check()
    assert ran == ([] if fault and state == "backfilling" else [state])


@pytest.mark.parametrize("waiting", [199, 200, 201])
@pytest.mark.parametrize("state", ["backfilling", "undoing"])
def test_a_cleanup_stores_old_mail_only_when_no_mail_is_left(full, monkeypatch, waiting, state):
    """A check takes 200 mails; with that many, more may be waiting."""
    ran: list[str] = []
    _cleanup(monkeypatch, state)
    monkeypatch.setattr(ec, "_run_window_backfill", lambda *a: ran.append("backfilling"))
    monkeypatch.setattr(ec, "_run_undo", lambda *a: ran.append("undoing"))
    _arrive(full, 41, 40 + waiting)
    full.check()
    assert len(full.text) == min(waiting, 200)
    assert ran == ([] if waiting >= 200 and state == "backfilling" else [state])


def test_a_mail_without_its_text_is_left_for_the_next_check(full, monkeypatch, caplog):
    """With the real clean-up reading: it would store the held mail, without text."""
    _cleanup(monkeypatch, "backfilling")
    monkeypatch.setattr(ec.eo, "_adapter_for", lambda sid, uid: eis.EmailImapSource(full.source))
    monkeypatch.setattr(ec.eo, "came_back", lambda *a: False)
    monkeypatch.setattr(
        ec,
        "_known_mail",
        lambda ms, url, user_id: (
            {"signal_id": "s", "category": "", "sender_hidden": True}
            if url in full.stored
            else None
        ),
    )
    monkeypatch.setattr("services.email_taxonomy.enabled_slugs", lambda user_id: set())
    monkeypatch.setattr(sp, "_load_profile", lambda user_id: None)
    monkeypatch.setattr(sp, "mailbox_removed", lambda sid: False)
    monkeypatch.setattr(sp, "process_signal", fm.process_signal)
    _arrive(full, 41, 43)
    full.client.broken = {43}
    full.check()
    assert sorted(full.text) == [41, 42]

    full.client.broken = set()
    full.check()
    assert full.text[43] == "text 43"
    assert "email_cleanup_tick_error" not in caplog.text


# ---- a reply to a filed mail ------------------------------------------------


@pytest.fixture
def reply(monkeypatch):
    env = types.SimpleNamespace(msg=None, stored_id="<filed@example.com>")

    class _Store:
        def fetch_one(self, q, params=None):
            if q.startswith("SELECT url FROM signals"):
                return {"url": "imap://11111111-1111-1111-1111-111111111111/100/5"}
            if "title" in q:
                return {
                    "from_addr": "bob@example.com",
                    "title": "Lunch?",
                    "email_message_id": env.stored_id if "email_message_id" in q else None,
                }
            return None

        def fetch_all(self, q, params=None):
            return []

        def execute(self, q, params=None):
            pass

    class _Adapter:
        conn = types.SimpleNamespace(username="alice@example.com")

        def __init__(self, source):
            pass

        def fetch_thread_headers(self, uid):
            return (100, None)  # filed: no longer in the inbox

        def append_to_drafts(self, mime_bytes, message_id):
            import email

            env.msg = email.message_from_bytes(mime_bytes)
            return {"folder": "Drafts", "message_id": message_id}

    def send(self, msg, **kw):
        env.msg = msg
        return SendResult(message_id=msg["Message-ID"], refused=())

    smtp = types.SimpleNamespace(
        host="smtp.example.com",
        port=587,
        username="alice@example.com",
        password="app-pw",
        auth_type="app_password",
        oauth_access_token=None,
    )
    monkeypatch.setattr(config, "get_metadata_store", lambda: _Store())
    monkeypatch.setattr(smtp_send, "_resolve_smtp", lambda sid, uid: smtp)
    monkeypatch.setattr(smtp_send, "_load_owned_source", lambda sid, uid: object())
    monkeypatch.setattr(eis, "EmailImapSource", _Adapter)
    monkeypatch.setattr(SmtpSender, "send", send)
    env.send = lambda: smtp_send._email_reply({"signal_id": "s1", "body": "ok"}, user_id="u1")
    env.draft = lambda: smtp_send._email_save_draft({"signal_id": "s1", "body": "ok"}, user_id="u1")
    return env


@pytest.mark.parametrize("way", ["send", "draft"])
def test_a_reply_to_a_filed_mail_keeps_its_thread(reply, way):
    getattr(reply, way)()
    assert reply.msg["In-Reply-To"] == "<filed@example.com>"
    assert reply.msg["References"] == "<filed@example.com>"


@pytest.mark.parametrize("way", ["send", "draft"])
def test_a_filed_mail_without_a_stored_id_has_no_thread_headers(reply, way):
    reply.stored_id = ""
    getattr(reply, way)()
    assert "In-Reply-To" not in reply.msg and "References" not in reply.msg
