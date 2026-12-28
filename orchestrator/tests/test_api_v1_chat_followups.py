# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``POST /api/v1/chat/followups`` — contract, per-member checks, concurrency (LUM-1041).

The model call is faked at the port (``config.get_llm_provider``). The fakes fail the way
the real adapters do: a provider in an Ollama prefill yields **nothing** and does not see
a cancel until its first token, so ``_Prefill`` blocks before its first event and ignores
the cancel flag; a generating provider stops at its next event, as ``suggest`` checks the
flag between events.

Hygiene: every test gets a fresh limiter, slot registry and ``local_llm_task``
semaphores; blocking fakes wait on an ``Event`` the test sets in a ``finally``, so no
worker outlives its test. Concurrent calls go through ``httpx.ASGITransport`` on the real
``main.app`` (both ``app.middleware("http")`` layers), inside the ``client`` fixture's
started app.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from models.llm import LLMEvent
from rate_limit import RequestRateLimiter
from routes.api_v1 import chat_followups as route

from services import chat_followups as svc
from services import local_llm_task

URL = "/api/v1/chat/followups"
BODY = {"model": "claude", "question": "When is the renewal?", "answer": "It renews in March."}
SECRET = "test-chat-followups-access-secret-do-not-use"


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(route, "_limiter", RequestRateLimiter(max_requests=30, window_seconds=60.0))
    monkeypatch.setattr(route, "_slots", route._MemberSlots())
    svc._SLOW_CACHE.clear()
    monkeypatch.setattr(
        local_llm_task,
        "_LLM_TASK_SLOTS",
        threading.BoundedSemaphore(local_llm_task._MAX_CONCURRENT_LLM_TASKS),
    )
    monkeypatch.setattr(
        local_llm_task,
        "_OPPORTUNISTIC_SLOTS",
        threading.BoundedSemaphore(local_llm_task._MAX_OPPORTUNISTIC_TASKS),
    )


@pytest.fixture
def fake_models(monkeypatch):
    import services.privacy_mode as privacy_mode

    import config as _config

    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)
    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: (model, None)
    )
    monkeypatch.setattr(
        _config,
        "get_model_config",
        lambda m: {
            "claude": {"base_url": None},
            "llama": {"base_url": "http://ollama:11434/v1"},
            "perplexity": {"base_url": "https://api.perplexity.ai"},
        }.get(m, {}),
    )
    monkeypatch.setattr(
        _config,
        "is_model_enabled",
        lambda model, *, user_id=None, _privacy_blocks_remote=False: True,
    )
    monkeypatch.setattr(_config, "is_local_model", lambda m: m == "llama")


# -- fakes at the LLM port ------------------------------------------------------------


class _Reply:
    def __init__(self, text='["What does it cover?","When is it due?"]') -> None:
        self.text = text
        self.calls = 0

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, **kw):
        self.calls += 1
        yield LLMEvent(type="text", content=self.text)
        yield LLMEvent(type="end", stop_reason="stop")


class _Prefill:
    """An Ollama prefill: nothing until ``gate``; a cancel is not seen meanwhile."""

    def __init__(self, gate: threading.Event) -> None:
        self.gate = gate
        self.calls = 0
        self.started = threading.Event()
        self.closed = threading.Event()

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, **kw):
        self.calls += 1
        self.started.set()
        try:
            self.gate.wait(10)
            yield LLMEvent(type="text", content='["Late one?"]')
            yield LLMEvent(type="end", stop_reason="stop")
        finally:
            self.closed.set()


class _Ticking:
    """A generating model: one text event per 0.1 s; ``suggest`` sees a cancel at the next."""

    def __init__(self) -> None:
        self.calls = 0
        self.started = threading.Event()
        self.closed = threading.Event()

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, **kw):
        self.calls += 1
        self.started.set()
        try:
            yield LLMEvent(type="text", content="[")
            for _ in range(100):
                time.sleep(0.1)
                yield LLMEvent(type="text", content=" ")
            yield LLMEvent(type="text", content='"Done?"]')
            yield LLMEvent(type="end", stop_reason="stop")
        finally:
            self.closed.set()


def _use(monkeypatch, *providers):
    """``get_llm_provider`` hands out ``providers`` in order (the last one repeats)."""
    import config as _config

    queue = list(providers)
    seen: list[tuple[str, str | None]] = []

    def _get(model, user_id=None):
        seen.append((model, user_id))
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(_config, "get_llm_provider", _get)
    return seen


def _auth(monkeypatch, user_id: str) -> dict[str, str]:
    monkeypatch.setenv("AUTH_SECRET", SECRET)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user_id, 'user')}"}


def _async_client():
    import main

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t")


def _permits_full() -> bool:
    shared = local_llm_task._LLM_TASK_SLOTS
    opp = local_llm_task._OPPORTUNISTIC_SLOTS
    n_shared = n_opp = 0
    while shared.acquire(blocking=False):
        n_shared += 1
    while opp.acquire(blocking=False):
        n_opp += 1
    for _ in range(n_shared):
        shared.release()
    for _ in range(n_opp):
        opp.release()
    return (n_shared, n_opp) == (
        local_llm_task._MAX_CONCURRENT_LLM_TASKS,
        local_llm_task._MAX_OPPORTUNISTIC_TASKS,
    )


async def _until(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.02)


# -- contract -------------------------------------------------------------------------


def test_happy_path_returns_suggestions(client, fake_models, monkeypatch):
    _use(monkeypatch, _Reply())
    r = client.post(URL, json=BODY)
    assert r.status_code == 200
    assert r.json() == {
        "suggestions": ["What does it cover?", "When is it due?"],
        "skipped": None,
    }


def test_requires_auth(client, fake_models, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", SECRET)
    provider = _Reply()
    _use(monkeypatch, provider)
    r = client.post(URL, json=BODY)
    assert r.status_code == 401
    assert provider.calls == 0


def test_validation_rejects_oversize_and_unknown(client, fake_models, monkeypatch):
    provider = _Reply()
    _use(monkeypatch, provider)
    assert client.post(URL, json={**BODY, "answer": "a" * 32_001}).status_code == 422
    assert client.post(URL, json={**BODY, "history": []}).status_code == 422
    assert client.post(URL, json={**BODY, "question": ""}).status_code == 422
    assert provider.calls == 0


def test_privacy_blocked_returns_empty(client, fake_models, monkeypatch, caplog):
    import services.privacy_mode as privacy_mode

    def _blocked(model, user_id):
        raise privacy_mode.PrivacyModeBlocked(model)

    monkeypatch.setattr(privacy_mode, "resolve_model_for_request", _blocked)
    provider = _Reply()
    seen = _use(monkeypatch, provider)
    with caplog.at_level(logging.INFO):
        r = client.post(URL, json=BODY)
    assert r.json() == {"suggestions": [], "skipped": None}
    assert seen == [] and provider.calls == 0
    assert "outcome=privacy_blocked" in caplog.text


def test_disabled_model_returns_empty(client, fake_models, monkeypatch):
    import config as _config

    monkeypatch.setattr(_config, "is_model_enabled", lambda model, **kw: False)
    provider = _Reply()
    seen = _use(monkeypatch, provider)
    assert client.post(URL, json=BODY).json()["suggestions"] == []
    assert seen == [] and provider.calls == 0


def test_provider_unavailable_returns_empty(client, fake_models, monkeypatch, caplog):
    from services.connector_credentials import ConnectorNotConfigured

    import config as _config

    def _missing(model, user_id=None):
        raise ConnectorNotConfigured("no key for secret-connector")

    monkeypatch.setattr(_config, "get_llm_provider", _missing)
    with caplog.at_level(logging.INFO):
        r = client.post(URL, json=BODY)
    assert r.status_code == 200 and r.json()["suggestions"] == []
    assert "outcome=provider_unavailable" in caplog.text
    assert "error=ConnectorNotConfigured" in caplog.text
    assert "secret-connector" not in caplog.text


def test_resolves_model_for_this_user(client, fake_models, monkeypatch):
    import services.privacy_mode as privacy_mode

    import config as _config

    users: dict[str, list] = {"resolve": [], "enabled": [], "blocks": []}

    def _resolve(model, user_id):
        users["resolve"].append(user_id)
        return model, None

    def _enabled(model, *, user_id=None, _privacy_blocks_remote=False):
        users["enabled"].append(user_id)
        return True

    def _blocks(user_id):
        users["blocks"].append(user_id)
        return False

    monkeypatch.setattr(privacy_mode, "resolve_model_for_request", _resolve)
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", _blocks)
    monkeypatch.setattr(_config, "is_model_enabled", _enabled)
    seen = _use(monkeypatch, _Reply())
    headers = _auth(monkeypatch, "alice")
    assert client.post(URL, json=BODY, headers=headers).status_code == 200
    assert users == {"resolve": ["alice"], "enabled": ["alice"], "blocks": ["alice"]}
    assert seen == [("claude", "alice")]


def test_privacy_fallback_model_is_used(client, fake_models, monkeypatch):
    import services.privacy_mode as privacy_mode

    monkeypatch.setattr(
        privacy_mode,
        "resolve_model_for_request",
        lambda model, user_id: ("llama", {"fallback": True}),
    )
    seen = _use(monkeypatch, _Reply())
    client.post(URL, json=BODY)
    assert [m for m, _ in seen] == ["llama"]


@pytest.fixture(params=["temporary chat", "saved chat, also after a restart"])
def cleaned_answer(request, monkeypatch):
    """``BODY``'s answer was made from a question with names and numbers hidden (LUM-1126)."""
    from services import cleaned_question as cq
    from services import conversations

    saved = [BODY["answer"]] if request.param.startswith("saved") else []
    chat = cq._Temporary(expires=float("inf"))
    chat.answers.add(cq._fingerprint(BODY["answer"]))
    temporary = {} if saved else {("alice", "t1"): chat}
    monkeypatch.setattr(cq, "_temporary", temporary)
    monkeypatch.setattr(
        conversations, "recent_cleaned_answers", lambda user_id: saved if user_id == "alice" else []
    )


def test_nothing_goes_online_under_an_answer_with_names_hidden(
    client, fake_models, cleaned_answer, monkeypatch, caplog
):
    """The answer holds the real names again. "Online AI allowed" would let the model be asked."""
    online = _Reply()
    seen = _use(monkeypatch, online)
    alice = _auth(monkeypatch, "alice")
    with caplog.at_level(logging.INFO):
        r = client.post(URL, json=BODY, headers=alice)
    assert r.json() == {"suggestions": [], "skipped": None}
    assert (seen, online.calls) == ([], 0)
    assert "outcome=cleaned_answer" in caplog.text
    # A model at home may read it, and any other answer goes to the online model as before.
    client.post(URL, json={**BODY, "model": "llama"}, headers=alice)
    client.post(URL, json={**BODY, "answer": "It renews in May."}, headers=alice)
    assert [m for m, _ in seen] == ["llama", "claude"]


@pytest.mark.parametrize("level,online_asked", [("allow_cleaned", False), ("allow_cloud", True)])
def test_the_cleaned_level_writes_follow_ups_at_home(client, monkeypatch, level, online_asked):
    """The level alone decides here; "Online AI allowed" shows that the test can tell."""
    import services.privacy_mode as privacy_mode
    from models.privacy_mode import InstancePrivacyMode

    import config as _config

    monkeypatch.setattr(
        privacy_mode, "_load_instance_mode", lambda store: InstancePrivacyMode(level)
    )
    monkeypatch.setattr(_config, "is_model_enabled", lambda model, **kw: True)
    seen = _use(monkeypatch, _Reply())
    client.post(URL, json=BODY)
    assert ("claude" in [m for m, _ in seen]) is online_asked


def test_rate_limited(client, fake_models, monkeypatch):
    monkeypatch.setattr(route, "_limiter", RequestRateLimiter(max_requests=1, window_seconds=60))
    provider = _Reply()
    _use(monkeypatch, provider)
    assert client.post(URL, json=BODY).json()["skipped"] is None
    second = client.post(URL, json=BODY)
    assert second.status_code == 200
    assert second.json() == {"suggestions": [], "skipped": "rate_limited"}
    assert provider.calls == 1


def test_search_grounded_model_skipped(client, fake_models, monkeypatch):
    provider = _Reply()
    seen = _use(monkeypatch, provider)
    r = client.post(URL, json={**BODY, "model": "perplexity"})
    assert r.json()["suggestions"] == []
    assert seen == [] and provider.calls == 0


def test_logs_no_content(client, fake_models, monkeypatch, caplog):
    _use(monkeypatch, _Reply())
    with caplog.at_level(logging.DEBUG):
        r = client.post(URL, json=BODY)
    assert r.json()["suggestions"]
    assert "outcome=ok count=2" in caplog.text
    for text in (BODY["question"], BODY["answer"], "What does it cover?", "When is it due?"):
        assert text not in caplog.text


# -- _MemberSlots ---------------------------------------------------------------------


def test_slots_claim_free_returns_slot():
    slots = route._MemberSlots()
    slot = slots.claim("u")
    assert slot is not None and slots.running("u") is slot


def test_slots_claim_while_running_cancels_and_returns_none():
    slots = route._MemberSlots()
    first = slots.claim("u")
    assert slots.claim("u") is None
    assert first.cancel.is_set()
    assert slots.running("u") is first


def test_slots_release_sets_done_and_removes_only_own():
    slots = route._MemberSlots()
    stale = route._Slot()
    current = slots.claim("u")
    slots.release("u", stale)
    assert stale.done.is_set()
    assert slots.running("u") is current
    slots.release("u", current)
    assert current.done.is_set() and slots.running("u") is None


def test_slots_claim_after_release_succeeds():
    slots = route._MemberSlots()
    first = slots.claim("u")
    slots.release("u", first)
    second = slots.claim("u")
    assert second is not None and second is not first


def test_slots_other_user_untouched():
    slots = route._MemberSlots()
    a = slots.claim("a")
    b = slots.claim("b")
    assert b is not None and not a.cancel.is_set()


# -- concurrency through main.app ------------------------------------------------------


async def test_busy_when_previous_worker_still_running(client, fake_models, monkeypatch):
    monkeypatch.setattr(route, "_PREV_WAIT_S", 0.3)
    gate = threading.Event()
    provider = _Prefill(gate)
    _use(monkeypatch, provider)
    try:
        async with _async_client() as ac:
            call1 = asyncio.create_task(ac.post(URL, json=BODY))
            await _until(provider.started.is_set)
            t0 = time.monotonic()
            r2 = await ac.post(URL, json=BODY)
            assert r2.json() == {"suggestions": [], "skipped": None}
            assert 0.25 <= time.monotonic() - t0 < 1.5
            assert provider.calls == 1
            gate.set()
            r1 = await call1
            assert r1.status_code == 200
    finally:
        gate.set()
    await _until(lambda: route._slots.running("default") is None)
    await _until(_permits_full)


async def test_third_call_after_busy_still_busy_while_first_runs(client, fake_models, monkeypatch):
    monkeypatch.setattr(route, "_PREV_WAIT_S", 0.3)
    gate = threading.Event()
    provider = _Prefill(gate)
    _use(monkeypatch, provider)
    submits = []
    real_submit = local_llm_task.submit_bounded

    def _counting(fn, **kw):
        submits.append(kw)
        return real_submit(fn, **kw)

    monkeypatch.setattr(local_llm_task, "submit_bounded", _counting)
    try:
        async with _async_client() as ac:
            call1 = asyncio.create_task(ac.post(URL, json=BODY))
            await _until(provider.started.is_set)
            first_slot = route._slots.running("default")
            assert (await ac.post(URL, json=BODY)).json()["suggestions"] == []
            # The busy call stored nothing: the first worker is still the recorded one.
            assert route._slots.running("default") is first_slot
            assert (await ac.post(URL, json=BODY)).json()["suggestions"] == []
            assert provider.calls == 1
            assert submits == [{"opportunistic": True}]
            gate.set()
            await call1
    finally:
        gate.set()
    await _until(_permits_full)


async def test_previous_worker_that_stops_lets_new_call_run(client, fake_models, monkeypatch):
    first = _Ticking()
    _use(monkeypatch, first, _Reply())
    async with _async_client() as ac:
        call1 = asyncio.create_task(ac.post(URL, json=BODY))
        await _until(first.started.is_set)
        r2 = await ac.post(URL, json=BODY)
        assert r2.json()["suggestions"] == ["What does it cover?", "When is it due?"]
        r1 = await call1
        assert r1.json()["suggestions"] == []
    assert first.closed.wait(5)
    await _until(_permits_full)


async def test_followups_sub_cap_returns_busy(client, fake_models, monkeypatch, caplog):
    gate = threading.Event()
    a, b = _Prefill(gate), _Prefill(gate)
    c = _Reply()
    _use(monkeypatch, a, b, c)
    ha, hb, hc = (_auth(monkeypatch, u) for u in ("ua", "ub", "uc"))
    try:
        async with _async_client() as ac:
            t1 = asyncio.create_task(ac.post(URL, json=BODY, headers=ha))
            await _until(a.started.is_set)
            t2 = asyncio.create_task(ac.post(URL, json=BODY, headers=hb))
            await _until(b.started.is_set)
            with caplog.at_level(logging.INFO):
                r3 = await ac.post(URL, json=BODY, headers=hc)
            assert r3.json() == {"suggestions": [], "skipped": None}
            assert "outcome=busy" in caplog.text
            assert c.calls == 0
            # The refused call left nothing recorded for its member.
            assert route._slots.running("uc") is None
            gate.set()
            await asyncio.gather(t1, t2)
    finally:
        gate.set()
    await _until(_permits_full)


def _raw_scope(body: bytes) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": URL,
        "raw_path": URL.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }


async def _raw_call(disconnect_after: float):
    """Drive ``main.app`` with raw ASGI: body, then ``http.disconnect`` after a delay."""
    import main

    body = json.dumps(BODY).encode()
    gone = asyncio.Event()
    sent = False
    messages: list[dict] = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    asyncio.get_running_loop().call_later(disconnect_after, gone.set)
    t0 = time.monotonic()
    await asyncio.wait_for(main.app(_raw_scope(body), receive, send), 10)
    return time.monotonic() - t0, messages


async def test_route_cancels_on_disconnect_through_main_app(
    client, fake_models, monkeypatch, caplog
):
    provider = _Ticking()
    _use(monkeypatch, provider)
    claimed: list = []
    real_claim = route._slots.claim

    def _claim(user_id):
        slot = real_claim(user_id)
        if slot is not None:
            claimed.append(slot)
        return slot

    monkeypatch.setattr(route._slots, "claim", _claim)
    with caplog.at_level(logging.INFO):
        elapsed, _ = await _raw_call(disconnect_after=0.3)
    assert elapsed < 1.5
    assert len(claimed) == 1 and claimed[0].cancel.is_set()
    assert "outcome=cancelled" in caplog.text
    assert provider.closed.wait(5)
    await _until(_permits_full)


async def test_disconnect_before_submit_never_calls_provider(client, fake_models, monkeypatch):
    gate = threading.Event()
    provider = _Prefill(gate)
    _use(monkeypatch, provider)
    try:
        async with _async_client() as ac:
            call1 = asyncio.create_task(ac.post(URL, json=BODY))
            await _until(provider.started.is_set)
            first_slot = route._slots.running("default")
            elapsed, _ = await _raw_call(disconnect_after=0.1)
            assert elapsed < 0.7
            assert provider.calls == 1
            assert route._slots.running("default") is first_slot
            gate.set()
            await call1
    finally:
        gate.set()
    await _until(_permits_full)


async def test_route_returns_at_deadline(client, fake_models, monkeypatch, caplog):
    monkeypatch.setattr(svc, "CLOUD_DEADLINE_S", 0.2)
    gate = threading.Event()
    provider = _Prefill(gate)
    _use(monkeypatch, provider)
    try:
        async with _async_client() as ac:
            t0 = time.monotonic()
            with caplog.at_level(logging.INFO):
                r = await ac.post(URL, json=BODY)
            elapsed = time.monotonic() - t0
            assert r.json() == {"suggestions": [], "skipped": None}
            assert 1.2 <= elapsed < 2.2
            assert "outcome=timeout" in caplog.text
            # The worker is still in its prefill: the slot stays recorded until it ends.
            assert route._slots.running("default") is not None
    finally:
        gate.set()
    await _until(lambda: route._slots.running("default") is None)
    await _until(_permits_full)


def test_local_model_is_sent_the_lower_caps(client, fake_models, monkeypatch):
    seen: list[list[dict]] = []

    class _Recording(_Reply):
        def chat_stream(self, messages, **kw):
            seen.append(messages)
            return super().chat_stream(messages, **kw)

    _use(monkeypatch, _Recording())
    body = {**BODY, "answer": "a" * 20_000}
    client.post(URL, json={**body, "model": "llama"})
    client.post(URL, json=body)
    local_len, cloud_len = (len(m[0]["content"]) for m in seen)
    assert local_len < svc.LOCAL_QUESTION_CHARS + svc.LOCAL_ANSWER_CHARS + 40
    assert cloud_len > svc.ANSWER_CHARS


def test_slow_local_model_is_skipped(client, fake_models, monkeypatch, caplog):
    monkeypatch.setattr(svc, "is_cpu_bound_local", lambda m: m == "llama")
    provider = _Reply()
    _use(monkeypatch, provider)
    with caplog.at_level(logging.INFO):
        r = client.post(URL, json={**BODY, "model": "llama"})
    assert r.json() == {"suggestions": [], "skipped": "slow_model"}
    assert provider.calls == 0
    assert "outcome=slow_model" in caplog.text
    # A cloud model is never checked against Ollama.
    assert client.post(URL, json=BODY).json()["suggestions"]


def test_model_checks_run_off_the_event_loop(client, fake_models, monkeypatch):
    """``is_local_model`` may ask Ollama over HTTP (``get_model_config`` → ``/api/tags``)."""
    import config as _config

    threads: list[str] = []

    def _recording_is_local(m):
        threads.append(threading.current_thread().name)
        return m == "llama"

    monkeypatch.setattr(_config, "is_local_model", _recording_is_local)
    _use(monkeypatch, _Reply())
    loop_thread = client.portal.call(lambda: threading.current_thread().name)
    assert client.post(URL, json={**BODY, "model": "llama"}).json()["suggestions"]
    assert threads and loop_thread not in threads


def test_worker_crash_is_still_an_empty_200(client, fake_models, monkeypatch, caplog):
    def _boom(*a, **kw):
        raise RecursionError("deeply nested")

    monkeypatch.setattr(svc, "suggest", _boom)
    _use(monkeypatch, _Reply())
    with caplog.at_level(logging.INFO):
        r = client.post(URL, json=BODY)
    assert r.status_code == 200
    assert r.json() == {"suggestions": [], "skipped": None}
    assert "outcome=error" in caplog.text and "error=RecursionError" in caplog.text
    assert "deeply nested" not in caplog.text
