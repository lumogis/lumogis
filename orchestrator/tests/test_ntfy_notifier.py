# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for adapters/ntfy_notifier.py.

Pins per-user resolution behavior introduced in the ADR 018 ntfy
migration:

* :meth:`NtfyNotifier.notify` resolves URL / topic / token per call
  via :func:`services.ntfy_runtime.load_ntfy_runtime_config` (no
  process-global env caching).
* ``connector_not_configured`` and ``credential_unavailable`` from
  the loader produce a graceful ``return False`` (no raise), with
  logs carrying the domain code.
* HTTP success / non-2xx / network errors map to True / False / False
  respectively.
* Authorization header only set when the resolved ``token`` is
  non-empty.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import httpx
import pytest

from services import connector_credentials as ccs


@pytest.fixture
def patched_loader(monkeypatch):
    """Patch :func:`load_ntfy_runtime_config` and capture calls.

    The adapter imports the symbol directly via
    ``from services.ntfy_runtime import load_ntfy_runtime_config``
    so we patch the binding on the adapter module, not the source.
    """
    captured: dict = {}

    def _set(impl):
        captured["impl"] = impl
        monkeypatch.setattr(
            "adapters.ntfy_notifier.load_ntfy_runtime_config",
            impl,
        )

    return _set


@pytest.fixture
def mock_httpx(monkeypatch):
    """Patch ``httpx.post`` on the adapter and capture invocations."""
    posts: list[dict] = []

    def _fake_post(url, content, headers, timeout):
        posts.append({"url": url, "content": content, "headers": dict(headers), "timeout": timeout})
        resp = MagicMock()
        resp.status_code = 200
        return resp

    monkeypatch.setattr("adapters.ntfy_notifier.httpx.post", _fake_post)
    return posts


def test_notify_success_posts_with_resolved_config(patched_loader, mock_httpx):
    patched_loader(lambda uid: {"url": "http://ntfy.lan:8088", "topic": uid, "token": "tok"})
    from adapters.ntfy_notifier import NtfyNotifier

    n = NtfyNotifier()
    ok = n.notify("hello", "world", priority=0.8, user_id="alice")

    assert ok is True
    assert len(mock_httpx) == 1
    sent = mock_httpx[0]
    assert sent["url"] == "http://ntfy.lan:8088/alice"
    assert sent["headers"]["Authorization"] == "Bearer tok"
    assert sent["headers"]["Title"] == b"hello"
    assert sent["headers"]["Priority"] == "4"  # priority 0.8 → high


def test_notify_omits_auth_header_when_no_token(patched_loader, mock_httpx):
    patched_loader(lambda uid: {"url": "http://ntfy:80", "topic": "t", "token": ""})
    from adapters.ntfy_notifier import NtfyNotifier

    n = NtfyNotifier()
    n.notify("t", "m", priority=0.5, user_id="alice")
    assert "Authorization" not in mock_httpx[0]["headers"]


def test_notify_returns_false_on_connector_not_configured(patched_loader, mock_httpx):
    def _raise(uid):
        raise ccs.ConnectorNotConfigured("no row")

    patched_loader(_raise)
    from adapters.ntfy_notifier import NtfyNotifier

    ok = NtfyNotifier().notify("t", "m", priority=0.5, user_id="alice")
    assert ok is False
    assert mock_httpx == []


def test_notify_returns_false_on_credential_unavailable(patched_loader, mock_httpx):
    def _raise(uid):
        raise ccs.CredentialUnavailable("bad ciphertext")

    patched_loader(_raise)
    from adapters.ntfy_notifier import NtfyNotifier

    ok = NtfyNotifier().notify("t", "m", priority=0.5, user_id="alice")
    assert ok is False
    assert mock_httpx == []


def test_notify_returns_false_on_non_2xx(patched_loader, monkeypatch):
    patched_loader(lambda uid: {"url": "http://ntfy:80", "topic": "t", "token": ""})
    m_pause = MagicMock()

    def _fake_post(url, content, headers, timeout):
        resp = MagicMock()
        resp.status_code = 500
        return resp

    monkeypatch.setattr("adapters.ntfy_notifier.httpx.post", _fake_post)
    monkeypatch.setattr("adapters.ntfy_notifier.ccs.set_delivery_paused", m_pause)

    from adapters.ntfy_notifier import NtfyNotifier

    assert NtfyNotifier().notify("t", "m", priority=0.5, user_id="alice") is False
    m_pause.assert_not_called()


def test_notify_returns_false_on_network_error(patched_loader, monkeypatch):
    patched_loader(lambda uid: {"url": "http://ntfy:80", "topic": "t", "token": ""})

    def _raise(*a, **kw):
        raise RuntimeError("connection refused")

    monkeypatch.setattr("adapters.ntfy_notifier.httpx.post", _raise)

    from adapters.ntfy_notifier import NtfyNotifier

    assert NtfyNotifier().notify("t", "m", priority=0.5, user_id="alice") is False


def test_priority_mapping():
    from adapters.ntfy_notifier import NtfyNotifier

    assert NtfyNotifier._map_priority(0.95) == 5
    assert NtfyNotifier._map_priority(0.8) == 4
    assert NtfyNotifier._map_priority(0.5) == 3
    assert NtfyNotifier._map_priority(0.1) == 1


def test_ntfy_upstream_410_pauses_row(monkeypatch, patched_loader):
    patched_loader(lambda uid: {"url": "http://ntfy:80", "topic": "t", "token": ""})
    m_pause = MagicMock()

    long_body = "x" * 900

    def _fake_post(url, content, headers, timeout):
        resp = MagicMock()
        resp.status_code = 410
        resp.text = long_body
        return resp

    monkeypatch.setattr("adapters.ntfy_notifier.httpx.post", _fake_post)
    monkeypatch.setattr("adapters.ntfy_notifier.ccs.set_delivery_paused", m_pause)

    monkeypatch.setattr(
        "adapters.ntfy_notifier.ccs.get_record",
        lambda uid, conn: MagicMock() if uid == "alice" else None,
    )

    from adapters.ntfy_notifier import NtfyNotifier

    assert NtfyNotifier().notify("t", "m", priority=0.5, user_id="alice") is False
    m_pause.assert_called_once()
    assert len(m_pause.call_args.kwargs["detail"]) <= 512
    assert m_pause.call_args.kwargs["reason"] == "ntfy_upstream_410"


def test_ntfy_upstream_410_skips_pause_without_user_row(monkeypatch, patched_loader):
    patched_loader(lambda uid: {"url": "http://ntfy:80", "topic": "t", "token": ""})
    m_pause = MagicMock()

    def _fake_post(url, content, headers, timeout):
        resp = MagicMock()
        resp.status_code = 410
        resp.text = "gone"
        return resp

    monkeypatch.setattr("adapters.ntfy_notifier.httpx.post", _fake_post)
    monkeypatch.setattr("adapters.ntfy_notifier.ccs.set_delivery_paused", m_pause)
    monkeypatch.setattr("adapters.ntfy_notifier.ccs.get_record", lambda _u, _c: None)

    from adapters.ntfy_notifier import NtfyNotifier

    assert NtfyNotifier().notify("t", "m", priority=0.5, user_id="nobody") is False
    m_pause.assert_not_called()


_TITLE = "Upcoming: Frauenarzt Dr. Müller"


def _not_set_up(uid):
    raise ccs.ConnectorNotConfigured("no row")


def _unreadable_key(uid):
    raise ccs.CredentialUnavailable("bad ciphertext")


def _set_up(uid):
    return {"url": "http://ntfy:80", "topic": "t", "token": ""}


def _answers(status):
    def post(url, content, headers, timeout):
        return MagicMock(status_code=status, text="gone")

    return post


def _raises_quoting_the_title(url, content, headers, timeout):
    raise ValueError(f"bad header {_TITLE!r}")


@pytest.mark.parametrize(
    ("loader", "post"),
    [
        (_not_set_up, _answers(200)),
        (_unreadable_key, _answers(200)),
        (_set_up, _answers(200)),
        (_set_up, _answers(500)),
        (_set_up, _answers(410)),
        (_set_up, _raises_quoting_the_title),
    ],
    ids=["not_set_up", "unreadable_key", "sent", "500", "410", "raises"],
)
def test_no_log_record_holds_the_title(monkeypatch, patched_loader, caplog, loader, post):
    patched_loader(loader)
    monkeypatch.setattr("adapters.ntfy_notifier.httpx.post", post)
    monkeypatch.setattr("adapters.ntfy_notifier.ccs.get_record", lambda _u, _c: None)
    caplog.set_level(logging.DEBUG)

    from adapters.ntfy_notifier import NtfyNotifier

    NtfyNotifier().notify(_TITLE, "m", priority=0.5, user_id="alice")
    assert caplog.records
    for record in caplog.records:
        line = record.getMessage() + str(record.__dict__)
        assert "Frauenarzt" not in line


def test_a_title_with_an_umlaut_arrives_as_utf8(patched_loader, monkeypatch):
    patched_loader(_set_up)
    sent: list[httpx.Request] = []

    def post(url, content, headers, timeout):
        sent.append(httpx.Request("POST", url, content=content, headers=headers))
        return MagicMock(status_code=200)

    monkeypatch.setattr("adapters.ntfy_notifier.httpx.post", post)

    from adapters.ntfy_notifier import NtfyNotifier

    assert NtfyNotifier().notify(_TITLE, "m", priority=0.5, user_id="alice") is True
    assert dict(sent[0].headers.raw)[b"Title"] == _TITLE.encode("utf-8")


def test_a_title_with_a_lone_surrogate_is_sent_and_does_not_raise(patched_loader, mock_httpx):
    patched_loader(_set_up)
    from adapters.ntfy_notifier import NtfyNotifier

    assert NtfyNotifier().notify("a\ud800b", "m", priority=0.5, user_id="alice") is True
    assert mock_httpx[0]["headers"]["Title"] == b"a?b"
