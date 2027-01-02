# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The start-up Ollama model download (LUM-1009).

``ollama_client`` is faked at its two functions and the clock is a hand-advanced fake;
``_run_cycle()`` runs synchronously (no thread). The fakes fail the way Ollama does:
an unreachable daemon raises ``httpx.ConnectError``, an error line in the pull stream
raises ``RuntimeError`` mid-iteration, a stalled stream keeps yielding the same byte count.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import httpx
import ollama_client
import pytest
import services.ollama_model_install as mod
import services.standard_model as standard_model

EMBEDDER = "nomic-embed-text"
CHAT = "llama3.2:3b"
CUSTOM = "secret-family-model:7b"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _ev(digest, completed, total, status="pulling"):
    return {
        "status": status,
        "digest": digest,
        "completed": completed,
        "total": total,
        "progress_pct": None,
    }


class FakeOllama:
    def __init__(self) -> None:
        self.present: set[str] = set()
        self.streams: dict[str, object] = {}
        self.calls: list[str] = []
        self.show_error: Exception | None = None
        self.finalized: list[tuple[str, object]] = []
        self.finalize_error: Exception | None = None
        self.on_call = None  # called before every fake call (lock assertion)

    def model_present(self, name, timeout=5.0):
        if self.on_call:
            self.on_call()
        self.calls.append(f"show:{name}")
        if self.show_error:
            raise self.show_error
        return name in self.present

    def iter_pull_progress(self, name, timeout=None, *, read_timeout=None):
        if self.on_call:
            self.on_call()
        self.calls.append(f"pull:{name}")
        gen = self.streams[name]
        for event in gen() if callable(gen) else gen:
            yield event
        self.present.add(name)

    def finalize(self, name, app_state):
        self.finalized.append((name, app_state))
        if self.finalize_error:
            raise self.finalize_error
        return None


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv("OLLAMA_SKIP_WAIT", raising=False)
    monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
    # A home that already existed: the start-up list is the variable's alone, as before.
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", CHAT)
    mod._reset_for_tests()
    monkeypatch.setattr(
        standard_model, "_choice", standard_model.Choice(None, "existing", "existing", False)
    )
    monkeypatch.setattr(standard_model, "_loaded", True)
    clock = Clock()
    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=clock, sleep=lambda s: None))
    fake = FakeOllama()
    monkeypatch.setattr(ollama_client, "model_present", fake.model_present)
    monkeypatch.setattr(ollama_client, "iter_pull_progress", fake.iter_pull_progress)
    import services.ollama_pull_jobs as pull_jobs

    monkeypatch.setattr(pull_jobs, "finalize_ollama_pull", fake.finalize)
    yield SimpleNamespace(fake=fake, clock=clock, mp=monkeypatch)
    mod._reset_for_tests()


def _items():
    return {i.role + ":" + str(n): i for n, i in enumerate(mod.public_status().items)}


# ── Idle / priming ──────────────────────────────────────────────────────────


def test_idle_before_start(env):
    assert mod.public_status() is None
    assert mod.in_progress() is False
    assert mod.jobs_may_run() is True

    class Boom:
        def add_job(self, *a, **k):
            raise RuntimeError("scheduler down")

    with pytest.raises(RuntimeError):
        mod.start(Boom(), object())
    mod.abandon()
    assert mod.public_status() is None
    assert mod.jobs_may_run() is True


def test_prime_holds_before_start(env):
    mod.prime()
    assert mod.in_progress() is True
    assert mod.jobs_may_run() is False
    assert mod.public_status().state == "checking"
    assert env.fake.calls == []  # no HTTP


def test_prime_does_nothing_under_skip_wait(env):
    env.mp.setenv("OLLAMA_SKIP_WAIT", "true")
    mod.prime()
    assert mod.in_progress() is False
    assert mod.public_status() is None
    assert mod.jobs_may_run() is True


def test_skip_wait_not_applicable(env):
    env.mp.setenv("OLLAMA_SKIP_WAIT", "true")
    added = []
    sched = SimpleNamespace(add_job=lambda *a, **k: added.append(k))
    mod.start(sched, object())
    assert added == []
    assert env.fake.calls == []
    assert mod.public_status() is None
    assert mod.in_progress() is False
    assert mod.kick(force=True) is False


# ── Happy paths ─────────────────────────────────────────────────────────────


def test_all_present_is_ready_without_pull(env):
    env.fake.present = {EMBEDDER, CHAT}
    mod._run_cycle()
    st = mod.public_status()
    assert st.state == "ready"
    assert [(i.role, i.state, i.bytes_done) for i in st.items] == [
        ("search", "ready", None),
        ("chat", "ready", None),
    ]
    assert not [c for c in env.fake.calls if c.startswith("pull:")]
    assert mod.jobs_may_run() is True


def test_missing_embedder_pulls_and_sums_layers(env):
    env.fake.present = {CHAT}
    env.fake.streams[EMBEDDER] = [
        _ev(None, None, None, "pulling manifest"),
        _ev("A", 0, 100),
        _ev("A", 100, 100),
        _ev("B", 0, 50),
        _ev("B", 50, 50),
        _ev(None, None, None, "success"),
    ]
    mod._run_cycle()
    st = mod.public_status()
    search = st.items[0]
    assert (search.state, search.bytes_done, search.bytes_total) == ("ready", 150, 150)
    assert st.state == "ready"
    assert env.fake.finalized == [(EMBEDDER, None)]


def test_search_before_chat(env):
    env.fake.streams[EMBEDDER] = [_ev("A", 1, 1)]
    env.fake.streams[CHAT] = [_ev("C", 1, 1)]
    mod._run_cycle()
    pulls = [c for c in env.fake.calls if c.startswith("pull:")]
    assert pulls == [f"pull:{EMBEDDER}", f"pull:{CHAT}"]
    assert [n for n, _ in env.fake.finalized] == [EMBEDDER, CHAT]


def test_between_items_stays_downloading(env):
    seen = []

    def chat_stream():
        seen.append(mod.public_status())
        yield _ev("C", 1, 2)
        yield _ev("C", 2, 2)

    env.fake.present = set()
    env.fake.streams[EMBEDDER] = [_ev("A", 1, 1)]
    env.fake.streams[CHAT] = chat_stream
    mod._run_cycle()
    assert seen[0].state == "downloading"
    assert [i.state for i in seen[0].items] == ["ready", "downloading"]


def test_between_items_no_checking_flash(env):
    """After the search model is downloaded, the chat model's presence check runs while
    the overall state is still ``downloading``, not the hidden ``checking``."""
    states = []
    real = env.fake.model_present

    def spy(name, timeout=5.0):
        if name == CHAT:
            states.append(mod.public_status().state)
        return real(name, timeout)

    env.mp.setattr(ollama_client, "model_present", spy)
    env.fake.streams[EMBEDDER] = [_ev("A", 1, 1)]
    env.fake.streams[CHAT] = [_ev("C", 1, 1)]
    mod._run_cycle()
    assert states and states[0] == "downloading"


def test_bytes_done_monotonic_and_total_grows_only(env):
    snaps = []

    def stream():
        for ev in [
            _ev("A", 10, 100),
            _ev("A", 5, 100),  # a reordered line must not move the bar back
            _ev("A", 60, 100),
            _ev("B", 0, 20),  # a small layer announced late: the total grows
            _ev("A", 100, 100),
        ]:
            yield ev
            snaps.append(mod.public_status().items[0])

    env.fake.present = {CHAT}
    env.fake.streams[EMBEDDER] = stream
    mod._run_cycle()
    done = [s.bytes_done for s in snaps]
    total = [s.bytes_total for s in snaps]
    assert done == sorted(done)
    assert total == sorted(total)
    assert total[0] == 100 and total[-1] == 120


# ── Failures ────────────────────────────────────────────────────────────────


def test_ollama_unreachable_waits_and_backs_off(env):
    env.fake.show_error = httpx.ConnectError("refused")
    mod.prime()
    mod._run_cycle()
    assert mod.public_status().state == "waiting_for_ollama"
    assert mod.jobs_may_run() is False
    assert mod.kick() is False  # inside the backoff
    env.clock.t += 31
    env.fake.show_error = None
    env.fake.present = {EMBEDDER, CHAT}
    assert mod.kick() is True
    # the worker thread finishes on its own; wait for it
    for _ in range(200):
        if mod.public_status().state == "ready":
            break
        threading.Event().wait(0.01)
    assert mod.public_status().state == "ready"


def test_show_5xx_is_waiting_not_failed(env):
    env.fake.show_error = ollama_client.OllamaUnavailable(500)
    mod._run_cycle()
    assert mod.public_status().state == "waiting_for_ollama"


def test_ollama_error_line_marks_failed_without_detail(env):
    env.fake.present = {CHAT}

    def stream():
        yield _ev("A", 1, 100)
        raise RuntimeError("pull model manifest: file does not exist")

    env.fake.streams[EMBEDDER] = stream
    mod._run_cycle()
    st = mod.public_status()
    assert st.state == "failed"
    assert st.items[0].state == "failed"
    assert st.reason == "other"
    assert "manifest" not in st.model_dump_json()


def test_disk_full_reason(env):
    env.fake.present = {CHAT}

    def stream():
        yield _ev("A", 1, 100)
        raise RuntimeError("write /root/.ollama/models/blobs/sha256-abc: No space left on device")

    env.fake.streams[EMBEDDER] = stream
    mod._run_cycle()
    st = mod.public_status()
    assert st.reason == "disk_full"
    dumped = st.model_dump_json()
    assert "space left" not in dumped.lower() and "blobs" not in dumped


def test_absent_after_success_is_failed(env):
    env.fake.present = {CHAT}

    def iter_without_adding(name, timeout=None, *, read_timeout=None):
        yield _ev("A", 1, 1)  # the stream ends "successfully" but the model never appears

    env.mp.setattr(ollama_client, "iter_pull_progress", iter_without_adding)
    mod._run_cycle()
    assert mod.public_status().state == "failed"
    assert env.fake.finalized == []


def test_failed_item_does_not_stop_cycle(env, monkeypatch):
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", "a, b")
    env.fake.present = {EMBEDDER}

    def a_stream():
        raise RuntimeError("boom")
        yield  # pragma: no cover

    env.fake.streams["a"] = a_stream
    env.fake.streams["b"] = [_ev("B", 1, 1)]
    mod._run_cycle()
    st = mod.public_status()
    assert st.state == "failed"
    assert [i.state for i in st.items] == ["ready", "failed", "ready"]
    # the next cycle retries only the failed one
    env.fake.calls.clear()
    env.fake.streams["a"] = [_ev("A", 1, 1)]
    mod._run_cycle()
    assert mod.public_status().state == "ready"
    assert [c for c in env.fake.calls if c.startswith("pull:")] == ["pull:a"]
    assert f"show:{EMBEDDER}" not in env.fake.calls


def _choose_gemma_during(env, events):
    def stream():
        env.mp.delenv("OLLAMA_EXTRA_MODELS")  # the first model leaves the list
        env.mp.setattr(
            standard_model,
            "_choice",
            standard_model.Choice("gemma-standard", "admin", "admin", True),
        )
        yield from events()

    return stream


@pytest.mark.parametrize("first_fails", [False, True])
def test_a_choice_made_during_a_download_is_not_missed(env, first_fails):
    gemma = "gemma4:12b-it-qat"
    env.fake.present = {EMBEDDER}

    def events():
        if first_fails:
            raise RuntimeError("boom")
        yield _ev("C", 1, 1)

    env.fake.streams[CHAT] = _choose_gemma_during(env, events)
    env.fake.streams[gemma] = [_ev("G", 1, 1)]
    mod._run_cycle()
    assert [c for c in env.fake.calls if c.startswith("pull:")] == [f"pull:{CHAT}", f"pull:{gemma}"]
    # A failed model that left the list does not fail the pass.
    assert mod.public_status().state == "ready"


def test_a_failing_model_ends_the_pass(env):
    env.fake.present = {EMBEDDER}

    def stream():
        raise RuntimeError("boom")
        yield  # pragma: no cover

    env.fake.streams[CHAT] = stream
    mod._run_cycle()
    assert env.fake.calls.count(f"pull:{CHAT}") == 1
    assert mod.public_status().state == "failed"


def test_stall_aborts_stream(env):
    env.fake.present = {CHAT}

    def stream():
        for _ in range(5):
            yield _ev("A", 50, 100)  # bytes never change
            env.clock.t += mod.STALL_SECONDS

    env.fake.streams[EMBEDDER] = stream
    mod._run_cycle()
    st = mod.public_status()
    assert st.state == "failed" and st.reason == "other"
    assert st.items[0].state == "failed"


def test_finalize_raises_item_stays_ready(env, caplog):
    env.fake.present = {CHAT}
    env.fake.finalize_error = ImportError("routes.admin missing")
    env.fake.streams[EMBEDDER] = [_ev("A", 1, 1)]
    with caplog.at_level("ERROR"):
        mod._run_cycle()
    st = mod.public_status()
    assert st.items[0].state == "ready"
    assert st.state == "ready"
    assert any("finalising" in r.getMessage() for r in caplog.records)


# ── Hold window ─────────────────────────────────────────────────────────────


def test_failed_holds_for_window_then_releases(env):
    env.fake.present = {CHAT}

    def boom():
        raise RuntimeError("boom")
        yield  # pragma: no cover

    env.fake.streams[EMBEDDER] = boom
    t0 = env.clock.t
    mod._run_cycle()
    assert mod.public_status().state == "failed"
    env.clock.t = t0 + 7199
    assert mod.jobs_may_run() is False
    env.clock.t = t0 + 7201
    assert mod.jobs_may_run() is True
    # a later success clears the streak; a new failure starts a new window
    env.fake.streams[EMBEDDER] = [_ev("A", 1, 1)]
    mod._run_cycle()
    assert mod.public_status().state == "ready"
    assert mod._failed_since is None
    env.fake.present.discard(EMBEDDER)
    env.fake.streams[EMBEDDER] = boom
    mod._items[0].state = "waiting"
    t1 = env.clock.t
    mod._run_cycle()
    env.clock.t = t1 + 7199
    assert mod.jobs_may_run() is False


def test_hold_is_released_even_while_a_retry_is_downloading(env):
    """The 2 h limit holds in every state: a retry that keeps stalling must not hold the
    queue again each cycle (code review, LUM-1009)."""
    mod._state = "failed"
    mod._failed_since = env.clock.t - mod.INSTALL_HOLD_AFTER_FAILURE_SECONDS - 1
    assert mod.jobs_may_run() is True
    mod._state = "downloading"  # the retry's pull is running
    assert mod.jobs_may_run() is True
    mod._state = "waiting_for_ollama"
    assert mod.jobs_may_run() is True
    # a first-ever download (no failure yet) is still held
    mod._failed_since = None
    mod._state = "downloading"
    assert mod.jobs_may_run() is False


def test_a_name_ollama_rejects_fails_instead_of_waiting(env):
    """/api/show answers 400 for a malformed OLLAMA_EXTRA_MODELS entry: that is a failed
    download (released after 2 h), never "waiting for Ollama" (which holds forever)."""
    env.fake.present = {EMBEDDER}
    env.mp.setenv("OLLAMA_EXTRA_MODELS", "bad name;")
    real = env.fake.model_present

    def show(name, timeout=5.0):
        return False if name == "bad name;" else real(name, timeout)  # 400 → False

    env.mp.setattr(ollama_client, "model_present", show)

    def refuse(name, timeout=None, *, read_timeout=None):
        raise RuntimeError("invalid model name")
        yield  # pragma: no cover

    env.mp.setattr(ollama_client, "iter_pull_progress", refuse)
    mod._run_cycle()
    st = mod.public_status()
    assert st.state == "failed"
    assert [i.state for i in st.items] == ["ready", "failed"]


def test_jobs_may_run_states(env):
    for state, expected in [
        ("idle", True),
        ("checking", False),
        ("waiting_for_ollama", False),
        ("downloading", False),
        ("ready", True),
    ]:
        mod._state = state
        assert mod.jobs_may_run() is expected, state
    mod._state = "failed"
    mod._failed_since = env.clock.t - 10
    assert mod.jobs_may_run() is False
    mod._failed_since = env.clock.t - mod.INSTALL_HOLD_AFTER_FAILURE_SECONDS - 1
    assert mod.jobs_may_run() is True
    env.mp.setenv("OLLAMA_SKIP_WAIT", "true")
    mod._state = "downloading"
    assert mod.jobs_may_run() is True  # not applicable


# ── Time left ───────────────────────────────────────────────────────────────


def test_seconds_left_none_in_first_ten_seconds(env, monkeypatch):
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", "")  # a waiting model has no size: no estimate
    captured = []

    def stream():
        yield _ev("A", 0, 3_000_000)
        env.clock.t += 5
        yield _ev("A", 500_000, 3_000_000)
        captured.append(mod.public_status().seconds_left)
        env.clock.t += 20
        yield _ev("A", 1_500_000, 3_000_000)
        captured.append(mod.public_status().seconds_left)

    env.fake.streams[EMBEDDER] = stream
    mod._run_cycle()
    assert captured[0] is None
    # the event is recorded after the read: 500 kB in 5 s = 100 kB/s; 2.5 MB left → 25 s
    assert captured[1] == 25


def test_seconds_left_known_rate(env):
    mod._state = "downloading"
    item = mod._Item(role="search", name=EMBEDDER, state="downloading")
    item.layers = {"A": (2_000_000, 3_000_000)}
    mod._items[:] = [item]
    mod._item_started_at = env.clock.t - 40
    mod._samples.clear()
    mod._samples.extend([(env.clock.t - 30, 2_000_000 - 3_000_000), (env.clock.t, 2_000_000)])
    # 3 000 000 B over 30 s = 100 000 B/s; 1 000 000 left → 10 s
    assert mod.public_status().seconds_left == 10
    # rate 0
    mod._samples.clear()
    mod._samples.extend([(env.clock.t - 30, 2_000_000), (env.clock.t, 2_000_000)])
    assert mod.public_status().seconds_left is None
    # a model that is not ready and has no known size → None
    mod._samples.clear()
    mod._samples.extend([(env.clock.t - 30, 0), (env.clock.t, 3_000_000)])
    mod._items.append(mod._Item(role="chat", name=CHAT, state="waiting"))
    assert mod.public_status().seconds_left is None


def test_samples_reset_between_items(env):
    seen = []

    def chat_stream():
        yield _ev("C", 0, 40_000_000)
        seen.append(mod.public_status().seconds_left)  # first seconds of chat: None
        env.clock.t += 5
        yield _ev("C", 1_000_000, 40_000_000)
        seen.append(mod.public_status().seconds_left)  # still < 10 s
        env.clock.t += 20
        yield _ev("C", 3_000_000, 40_000_000)
        seen.append(mod.public_status().seconds_left)  # now derived from chat samples

    env.fake.streams[CHAT] = chat_stream

    def search_stream():  # the search model was fast: 10 MB/s
        yield _ev("A", 0, 10_000_000)
        env.clock.t += 1
        yield _ev("A", 10_000_000, 10_000_000)

    env.fake.streams[EMBEDDER] = search_stream
    mod._run_cycle()
    assert seen[0] is None and seen[1] is None
    # chat rate is (3M-0)/25 s = 120 kB/s → ~37 MB left → ~309 s; never the 10 MB/s rate
    assert seen[2] is not None and seen[2] > 100


# ── Misc contracts ──────────────────────────────────────────────────────────


def test_extra_models_unset_default_and_empty_none(env, monkeypatch):
    import config

    monkeypatch.delenv("OLLAMA_EXTRA_MODELS")
    assert config.get_ollama_startup_models() == [("search", EMBEDDER)]
    # The standard alone brings a chat model.
    monkeypatch.setattr(
        standard_model, "_choice", standard_model.Choice("gemma-standard", "admin", "admin", True)
    )
    assert config.get_ollama_startup_models() == [
        ("search", EMBEDDER),
        ("chat", "gemma4:12b-it-qat"),
    ]
    monkeypatch.setattr(
        standard_model, "_choice", standard_model.Choice(None, "existing", "existing", False)
    )
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", "")
    assert config.get_ollama_startup_models() == [("search", EMBEDDER)]
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", "a, b ,a")
    assert config.get_ollama_startup_models() == [
        ("search", EMBEDDER),
        ("chat", "a"),
        ("chat", "b"),
    ]
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", f"{EMBEDDER},x")
    assert config.get_ollama_startup_models() == [("search", EMBEDDER), ("chat", "x")]


def test_empty_extra_models_has_only_search_item(env, monkeypatch):
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", "")
    env.fake.present = {EMBEDDER}
    mod._run_cycle()
    st = mod.public_status()
    assert [i.role for i in st.items] == ["search"]
    assert st.state == "ready"


def test_no_http_under_lock(env):
    def check():
        assert not mod._lock.locked(), "an HTTP call ran under the module lock"

    env.fake.on_call = check
    env.fake.streams[EMBEDDER] = [_ev("A", 1, 2), _ev("A", 2, 2)]
    env.fake.streams[CHAT] = [_ev("C", 1, 1)]
    mod._run_cycle()
    assert mod.public_status().state == "ready"


def test_kick_busy_returns_false_and_publish_clears_worker(env):
    mod.prime()
    mod._worker = threading.current_thread()
    assert mod.kick(force=True) is False
    mod._finish("ready")
    assert mod._worker is None
    env.fake.present = {EMBEDDER, CHAT}
    assert mod.kick(force=True) is True
    for _ in range(200):
        if mod._worker is None:
            break
        threading.Event().wait(0.01)
    assert mod._worker is None


@pytest.mark.parametrize("scenario", ["downloading", "failed", "ready", "waiting"])
def test_public_status_never_contains_model_names(env, monkeypatch, scenario):
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", CUSTOM)
    if scenario == "waiting":
        env.fake.show_error = httpx.ConnectError("refused")
    elif scenario == "ready":
        env.fake.present = {EMBEDDER, CUSTOM}
    elif scenario == "failed":
        env.fake.present = {EMBEDDER}

        def stream():
            raise RuntimeError(f"pull {CUSTOM}: boom")
            yield  # pragma: no cover

        env.fake.streams[CUSTOM] = stream
    else:
        env.fake.present = {EMBEDDER}
        seen = []

        def stream():
            yield _ev("sha256:abc", 1, 2)
            seen.append(mod.public_status().model_dump_json())
            yield _ev("sha256:abc", 2, 2)

        env.fake.streams[CUSTOM] = stream
    mod._run_cycle()
    dumped = [mod.public_status().model_dump_json()]
    if scenario == "downloading":
        dumped += seen
    for text in dumped:
        for needle in (EMBEDDER, "llama3.2", CUSTOM, "secret-family", "sha256"):
            assert needle not in text


# ── Warm-up of the bigger standard model (LUM-1085) ─────────────────────────


@pytest.fixture
def warmed(env, monkeypatch):
    calls = []
    monkeypatch.setattr(ollama_client, "warm_up", lambda name: calls.append(name))
    return calls


def _gemma_home(env):
    env.mp.setattr(
        standard_model, "_choice", standard_model.Choice("gemma-standard", "first_run", "ok", True)
    )
    env.fake.present = {EMBEDDER, CHAT, "gemma4:12b-it-qat"}


def test_the_bigger_model_is_loaded_once_after_a_start(env, warmed):
    _gemma_home(env)
    mod._worker_main()
    mod._worker_main()
    assert warmed == ["gemma4:12b-it-qat"]
    assert mod.public_status().state == "ready"


def test_a_small_model_home_loads_nothing(env, warmed):
    env.fake.present = {EMBEDDER, CHAT}
    mod._worker_main()
    assert warmed == []


def test_a_choice_loaded_late_is_still_warmed_up(env, warmed):
    env.fake.present = {EMBEDDER, CHAT}
    mod._worker_main()
    _gemma_home(env)
    mod._worker_main()
    assert warmed == ["gemma4:12b-it-qat"]


def test_nothing_is_loaded_before_the_download_is_ready(env, warmed):
    _gemma_home(env)
    env.fake.present = set()
    env.mp.setattr(mod, "_install_one", lambda item: "failed")
    mod._worker_main()
    assert warmed == []


def test_a_failed_warm_up_changes_nothing_else(env, monkeypatch, caplog):
    _gemma_home(env)

    def boom(name):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(ollama_client, "warm_up", boom)
    mod._worker_main()
    assert mod.public_status().state == "ready"
    assert mod.jobs_may_run() is True
    assert "secret detail" not in caplog.text
