# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Is the configured speech model installed in the sidecar? If not, install it once (LUM-995).

Two models live in the one Speaches container: the speech-to-text model (:data:`STT`) and,
since LUM-1042, the text-to-speech voice (:data:`TTS`). Each is one :class:`SpeechModelReadiness`
instance with its own state and backoff; the module-level functions are the STT wrappers the
older callers use. TTS installs only after STT has *settled* (the same "search model first"
rule as ``ollama_model_install``), so dictation works first on a fresh install.

Speaches 0.8 answers ``/health`` before any model exists and does not install one by
itself, so a clean Release install would have a running sidecar that rejects every
transcription. Core owns the install: one attempt at start-up, a retry job with
backoff, and an on-demand install when a transcription finds the model missing.

Design rules (the plan's "Locking rule"):

* **One process only.** State is per instance, held at module level, because Core refuses to
  boot with more than one worker (LUM-832); a multi-worker Core would run one install per worker.
* Every read and write of an instance's state takes its ``_lock``; **no HTTP call runs under
  it**. A worker does its calls unlocked, then *publishes* the result and clears
  ``_worker`` in one critical section. ``kick()`` treats "busy" as
  ``_worker is not None``, so a kick right after a publish is never lost.
* A transcription that finds the model missing calls :func:`note_model_missing`. It
  never changes the state itself: the state moves only when the sidecar answers
  ``GET /v1/models/{id}``.
* Services never import adapters: the adapter is reached through
  ``config.get_speech_to_text()`` and recognised by the :class:`SpeechModelInstaller`
  protocol.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from typing import Literal

import httpx
from ports.speech_to_text import SpeechModelInstaller
from ports.speech_to_text import SttModelUnknown
from ports.speech_to_text import SttUnreachable

import config

_log = logging.getLogger(__name__)

ModelState = Literal[
    "not_applicable",
    "unknown",
    "installing",
    "ready",
    "unreachable",
    "unknown_model",
    "failed",
]

# ``owner/name`` or ``name``: letters, digits, ``.``, ``_``, ``-``; no ``..`` segment.
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}(/[A-Za-z0-9][A-Za-z0-9._-]{0,99})?$")

_BACKOFF_BASE_SEC = 30
_BACKOFF_CAP_SEC = 900
_RETRY_INTERVAL_SEC = 30


@dataclass
class _Outcome:
    state: ModelState
    detail: str = ""
    gen: int = 0  # _miss_gen seen right before the deciding check
    hint: bool = False  # a miss was pending, yet the model was already installed
    timed_out: bool = False  # the install call hit its read timeout


def _delay_for(failures: int, state: str, timed_out: bool) -> float:
    if state == "unknown_model":
        return float(_BACKOFF_CAP_SEC)
    delay = float(min(_BACKOFF_BASE_SEC * 2 ** max(failures - 1, 0), _BACKOFF_CAP_SEC))
    if timed_out:
        # Speaches keeps downloading after Core gives up; a second POST 30 s later
        # would race the first. Both speech models share the one install timeout.
        try:
            delay = max(delay, float(config.get_stt_model_install_timeout_sec()))
        except Exception:
            delay = max(delay, 900.0)
    return delay


class SpeechModelReadiness:
    """State, single-flight worker and backoff for ONE speech model (``stt`` or ``tts``).

    Locking rule (see the module docstring): every access to the instance state takes
    ``self._lock`` and no HTTP call runs under it.
    """

    def __init__(
        self,
        kind: Literal["stt", "tts"],
        *,
        backend_applicable: Callable[[], bool],
        get_adapter: Callable[[], Any],
        get_model: Callable[[], str],
        env_model_name: str,
        may_start: Callable[[], bool] = lambda: True,
    ) -> None:
        self.kind = kind
        self._backend_applicable = backend_applicable
        self._get_adapter = get_adapter
        self._get_model = get_model
        self._env_model_name = env_model_name
        self._may_start = may_start
        self._lock = threading.Lock()
        self._reset_locked()

    def _reset_locked(self) -> None:
        self._state: ModelState = "unknown"
        self._worker: threading.Thread | None = None
        self._failures = 0
        self._next_attempt_at = 0.0  # time.monotonic()
        self._last_logged_state: str | None = None
        self._miss_gen = 0  # incremented by every note_model_missing()
        self._miss_pending = False  # a miss arrived since a run last looked
        self._hint_logged = False
        self._resolve_error_logged = False

    def _reset_for_tests(self) -> None:
        """Clear this instance's state (tests only)."""
        with self._lock:
            self._reset_locked()

    def _applicable(self) -> bool:
        """True when the wired backend is a sidecar whose model Core can manage. May raise."""
        if not self._backend_applicable():
            return False
        return isinstance(self._get_adapter(), SpeechModelInstaller)

    def _note_config_error(self, exc: BaseException) -> bool:
        """Log a TTS setting error once, by variable name. True when the kind is ``tts``."""
        if self.kind != "tts" or not isinstance(exc, RuntimeError):
            return False
        config._tts_config_error_once(config.tts_config_error_env(exc))
        return True

    def state(self) -> ModelState:
        """Current model state. Never raises: a config error reads as ``failed``."""
        try:
            if not self._applicable():
                return "not_applicable"
        except Exception as exc:
            if self._note_config_error(exc):
                return "failed"
            with self._lock:
                first = not self._resolve_error_logged
                self._resolve_error_logged = True
            if first:
                _log.error(
                    "event=%s_model_state state=failed detail=%s",
                    self.kind,
                    f"cannot resolve {self.kind.upper()}: {exc}",
                )
            return "failed"
        with self._lock:
            return self._state

    def _log_state(self, new: str, model: str, detail: str) -> None:
        """One line per state change, never per tick. Caller holds ``self._lock``."""
        if new == "installing" and self._last_logged_state in (
            "failed",
            "unreachable",
            "unknown_model",
        ):
            return  # a retry's "installing" would log every attempt; the result logs once
        if new == self._last_logged_state:
            return
        self._last_logged_state = new
        msg = "event=%s_model_state state=%s model=%s detail=%s"
        if new == "unknown_model":
            _log.error(msg, self.kind, new, model, detail)
        elif new in ("failed", "unreachable"):
            _log.warning(msg, self.kind, new, model, detail)
        else:
            _log.info(msg, self.kind, new, model, detail)

    def _snapshot(self) -> tuple[int, bool]:
        """Read the miss counter and consume the pending flag, right before a check."""
        with self._lock:
            pending, self._miss_pending = self._miss_pending, False
            return self._miss_gen, pending

    def _set_installing(self, model: str) -> None:
        with self._lock:
            self._state = "installing"
            self._log_state("installing", model, "downloading the speech model")

    def _run_cycle(self, model: str) -> _Outcome:
        """One check-and-install pass. Makes the HTTP calls; holds no lock while doing so."""
        env = self._env_model_name
        if not _MODEL_ID_RE.match(model) or ".." in model.split("/"):
            return _Outcome(
                "unknown_model",
                f"{env} {model!r} is not a valid model id; use owner/name "
                "(letters, digits, '.', '_', '-')",
            )
        try:
            try:
                adapter = self._get_adapter()
            except RuntimeError as exc:
                if self._note_config_error(exc):
                    return _Outcome("failed", "a TTS setting is invalid; see the server log")
                raise
            if not isinstance(adapter, SpeechModelInstaller):
                return _Outcome("failed", "the speech engine cannot install models")
            gen, pending = self._snapshot()
            if adapter.model_installed(model):
                return _Outcome("ready", gen=gen, hint=pending)
            self._set_installing(model)
            adapter.install_model(model)
            gen, _ = self._snapshot()
            if adapter.model_installed(model):
                return _Outcome("ready", gen=gen)
            # Speaches #587: the install call can report success with the model absent.
            return _Outcome("failed", "the install call succeeded but the model is still absent")
        except SttUnreachable as exc:
            return _Outcome("unreachable", str(exc))
        except SttModelUnknown:
            return _Outcome(
                "unknown_model", f"{env} {model!r} is not a model the speech engine knows"
            )
        except httpx.ReadTimeout:
            return _Outcome("failed", "the model download did not finish in time", timed_out=True)
        except Exception as exc:
            # ValueError from the adapter carries the sidecar's status and body head.
            _log.exception("event=%s_model_install_error model=%s", self.kind, model)
            return _Outcome("failed", str(exc)[:300])

    def _publish_locked(self, out: _Outcome, model: str, may_rerun: bool) -> bool:
        """Apply an outcome. Returns True when the worker should run once more."""
        if out.state == "ready":
            self._state = "ready"
            self._failures = 0
            self._next_attempt_at = 0.0
            self._log_state("ready", model, "the speech model is installed")
            if out.hint and not self._hint_logged and self.kind == "stt":
                self._hint_logged = True
                _log.warning(
                    "event=stt_404_with_model_installed model=%s "
                    'hint="check STT_SIDECAR_TRANSCRIBE_PATH and STT_MODEL"',
                    model,
                )
            if self._miss_gen != out.gen and may_rerun:
                return True  # a miss arrived after the deciding check (e.g. a volume reset)
            self._miss_pending = False
            return False
        self._hint_logged = False
        # The miss that may be pending is already answered by this failure and its backoff;
        # left set, the retry would read an installed model as a "wrong transcribe path".
        self._miss_pending = False
        self._state = out.state  # type: ignore[assignment]
        self._failures += 1
        self._next_attempt_at = time.monotonic() + _delay_for(
            self._failures, out.state, out.timed_out
        )
        self._log_state(out.state, model, out.detail)
        return False

    def _ensure(self, *, clear_worker: bool) -> ModelState:
        model = self._get_model()
        reran = False
        while True:
            out = self._run_cycle(model)
            with self._lock:
                rerun = self._publish_locked(out, model, may_rerun=not reran)
                if not rerun and clear_worker:
                    self._worker = None  # last act: a kick after this publish is never lost
                result: ModelState = self._state
            if not rerun:
                return result
            reran = True

    def ensure_model_sync(self) -> ModelState:
        """Check the model and install it when missing; blocking (tests and the worker).

        Ignores ``may_start``: it is the worker's own entry, and tests call it directly.
        """
        try:
            if not self._applicable():
                return "not_applicable"
        except Exception:
            return self.state()
        return self._ensure(clear_worker=False)

    def _worker_main(self) -> None:
        try:
            self._ensure(clear_worker=True)
        except Exception:
            _log.exception("event=%s_model_worker_error", self.kind)
            with self._lock:
                self._state = "failed"
        finally:
            with self._lock:
                if self._worker is threading.current_thread():
                    self._worker = None

    def kick(self, *, force: bool = False) -> bool:
        """Start a background check-and-install unless one is running. Non-blocking.

        ``may_start`` is checked on every kick, forced or not (``force`` only skips the
        ``ready`` and backoff checks); a ``False`` from it changes no state and no backoff.
        """
        try:
            if not self._applicable():
                return False
        except Exception:
            pass  # a config error: let the worker record it as ``failed`` with a backoff
        try:
            if not self._may_start():
                return False
        except Exception:
            return False
        with self._lock:
            if self._worker is not None:
                return False
            if self._state == "ready" and not force:
                return False
            if not force and time.monotonic() < self._next_attempt_at:
                return False
            thread = threading.Thread(
                target=self._worker_main, name=f"{self.kind}-model-install", daemon=True
            )
            self._worker = thread
        try:
            thread.start()
        except Exception:
            with self._lock:
                if self._worker is thread:
                    self._worker = None
            _log.exception("event=%s_model_thread_start_failed", self.kind)
            return False
        return True

    def note_model_missing(self) -> None:
        """A request found the model missing. Starts an install; never waits for it.

        Changes no state: it moves only when the sidecar answers the model check.
        """
        with self._lock:
            self._miss_pending = True
            self._miss_gen += 1
            st = self._state
        # Force only the first miss after a working model (e.g. a volume reset). Any other
        # state is governed by the backoff and the retry job, so repeated clicks do not each
        # start an install POST.
        self.kick(force=st in ("ready", "unknown"))


def _stt_backend_applicable() -> bool:
    return config.get_stt_backend() == "whisper_sidecar"


def _tts_backend_applicable() -> bool:
    return config.get_tts_backend() == "speaches"


STT = SpeechModelReadiness(
    "stt",
    backend_applicable=_stt_backend_applicable,
    get_adapter=lambda: config.get_speech_to_text(),
    get_model=lambda: config.get_stt_model(),
    env_model_name="STT_MODEL",
)

# The voice installs after the transcription model has *settled* (any state but
# ``unknown`` and ``installing``): ordering, not dependency, so a broken STT_MODEL does not
# hold the voice back for ever.
TTS = SpeechModelReadiness(
    "tts",
    backend_applicable=_tts_backend_applicable,
    get_adapter=lambda: config.get_text_to_speech(),
    get_model=lambda: config.get_tts_model(),
    env_model_name="TTS_MODEL",
    may_start=lambda: STT.state() not in ("unknown", "installing"),
)


def _reset_for_tests() -> None:
    """Clear both instances (tests only)."""
    STT._reset_for_tests()
    TTS._reset_for_tests()


def state() -> ModelState:
    """STT model state (the callers that predate TTS)."""
    return STT.state()


def kick(*, force: bool = False) -> bool:
    return STT.kick(force=force)


def note_model_missing() -> None:
    STT.note_model_missing()


def ensure_model_sync() -> ModelState:
    return STT.ensure_model_sync()


def _retry_tick() -> None:
    STT.kick()
    TTS.kick()


def start(scheduler) -> None:
    """Start-up hook: one attempt now per model, plus a retry job for the life of the process."""
    if STT.state() == "not_applicable" and TTS.state() == "not_applicable":
        return
    STT.kick(force=True)
    TTS.kick(force=True)  # held by ``may_start`` until STT has settled; the retry job follows
    if scheduler:
        scheduler.add_job(
            _retry_tick,
            trigger="interval",
            seconds=_RETRY_INTERVAL_SEC,
            id="stt_model_readiness_retry",
            name="Speech model readiness retry",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=30,
        )
        _log.info(
            "Speech model readiness retry job registered (every %d seconds)", _RETRY_INTERVAL_SEC
        )
