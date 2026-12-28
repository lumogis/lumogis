# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Update Lumogis from Settings → Health and backups (LUM-1088).

Core **decides and records**; it never runs ``docker`` (the ``graph_toggle`` rule).
This module checks that the new release can be installed from here, shows its
notes, and on request asks the stack-control sidecar to launch a short-lived
updater container (``scripts/update/release-update.sh`` in stack-control's own
image). The updater writes its progress to ``<install>/.lumogis-state/`` and Core
reads it back; Core mounts the install folder, so a recreated stack-control does
not matter.

Four ``app_settings`` keys hold the run record: ``app_update_run_id``,
``app_update_started_at``, ``app_update_target`` and ``app_update_audited_run_id``.
The first three are written, with the real run id, **before** stack-control is
called: the updater's backup runs later in the same run, so a snapshot that is
restored by a rollback still names this run.

Sections: eligibility → release manifest → run record and status file → start.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from typing import Any
from typing import get_args
from typing import get_type_hints
from urllib.parse import urlparse

import auth
import httpx
import settings_store
import yaml
from __version__ import __version__ as CORE_VERSION
from models.api_v1 import AdminAppUpdateState
from models.api_v1 import AppUpdateManualStep
from models.api_v1 import AppUpdateRefusal
from models.api_v1 import AppUpdateRun
from models.api_v1 import AppUpdateRunCode
from packaging.version import InvalidVersion
from packaging.version import Version
from services.capped_body import read_capped_body

import config
from services import backup_status
from services import compose_toggle
from services import graph_toggle
from services import host_env
from services import stack_control
from services import update_check

_log = logging.getLogger(__name__)

# --------------------------------------------------------------------- constants

PROJECT = Path("/project")
STATE_DIR_NAME = ".lumogis-state"
STATUS_FILE_NAME = "update-status.json"
HEARTBEAT_FILE_NAME = "update-heartbeat"
MARKER_FILE_NAME = "update-in-progress"

STARTING_GRACE = timedelta(seconds=120)
HEARTBEAT_STALE = timedelta(seconds=120)
FINISHED_SHOWN_FOR = timedelta(hours=24)
_MARKER_COUNTS_S = 24 * 3600
STATUS_MAX_BYTES = 16 * 1024
NOTES_MAX_CHARS = 20000
MANIFEST_MAX_BYTES = 65536
MANIFEST_ASSET = "update-manifest.json"
MANIFEST_TTL_SEC = 3600.0
MANIFEST_FAILURE_TTL_SEC = 300.0
MANIFEST_TIMEOUT_SEC = 4.0
DEFAULT_HEALTH_TIMEOUT_SEC = 600
LAUNCH_TIMEOUT = httpx.Timeout(60.0, connect=5.0)

# One rule for every version in this feature: plain X.Y.Z (mirrored in stack-control
# and the updater script).
VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_STEP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{16}$")
_SNAPSHOT_RE = re.compile(r"^\d{8}-\d{6}$")

# The keys of ``scripts/release/build_release_compose.IMAGES``; a test keeps the
# three copies (this, the updater script, the release builder) equal.
LUMOGIS_SERVICES = frozenset(
    {
        "orchestrator",
        "lumogis-web",
        "stack-control",
        "backup",
        "caddy",
        "lumogis-graph",
        "lumogis-cleaner",
    }
)

KEY_RUN_ID = "app_update_run_id"
KEY_STARTED = "app_update_started_at"
KEY_TARGET = "app_update_target"
KEY_AUDITED = "app_update_audited_run_id"
_RECORD_KEYS = (KEY_RUN_ID, KEY_STARTED, KEY_TARGET, KEY_AUDITED)
_RECORD_SQL = "SELECT key, value FROM app_settings WHERE key = ANY(%s)"

# "starting" is Core's own phase, never written by the updater.
_FILE_PHASES = frozenset(get_args(get_type_hints(AppUpdateRun)["phase"])) - {"starting"}
_FILE_RESULTS = frozenset(get_args(get_args(get_type_hints(AppUpdateRun)["result"])[0]))
_FILE_CODES = frozenset(get_args(AppUpdateRunCode))
_FILE_KEYS = frozenset(
    {
        "schema",
        "run_id",
        "from_version",
        "target_version",
        "phase",
        "result",
        "code",
        "snapshot_id",
        "safety_snapshot_id",
        "restored",
        "started_at",
        "updated_at",
        "finished_at",
        "health_timeout_sec",
        "log_file",
    }
)
# From these phases on, an updater that died may have moved the ``:release`` names.
_PAST_PREFLIGHT = frozenset({"downloading", "backing_up", "restarting", "checking", "rolling_back"})

_start_lock = threading.Lock()
_audit_lock = threading.Lock()
_manifest_lock = threading.Lock()


# ---------------------------------------------------------------------- outcomes


class Refused(Exception):
    """The update cannot start; ``code`` is an ``AppUpdateRefusalCode``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class InProgress(Exception):
    """An update is already running (ours, or stack-control answered ``busy``)."""


class TargetChanged(Exception):
    """The confirmed ``target_version`` is no longer the latest release."""

    def __init__(self, latest_version: str | None) -> None:
        super().__init__(latest_version or "")
        self.latest_version = latest_version


class LaunchFailed(Exception):
    """stack-control could not be asked, or refused. ``code`` is the HTTP error code."""

    def __init__(self, code: str, detail_code: str | None = None) -> None:
        super().__init__(code)
        self.code = code  # "no_stack_control" (nothing sent) or "launch_failed"
        self.detail_code = detail_code


class _ManifestError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code  # "manifest_unavailable" | "manifest_invalid"


# ------------------------------------------------------------------------ helpers


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _version(text: str) -> Version | None:
    try:
        return Version(text)
    except InvalidVersion:
        return None


def _state_dir() -> Path:
    return PROJECT / STATE_DIR_NAME


def _env_path() -> Path:
    return PROJECT / ".env"


def _compose_path() -> Path:
    return PROJECT / "docker-compose.yml"


# ------------------------------------------------------------------ run record


@dataclass(frozen=True)
class _Record:
    run_id: str = ""
    started_at: datetime | None = None
    target: str = ""
    audited_run_id: str = ""


def _fetch_record_values() -> dict[str, str]:
    rows = config.get_metadata_store().fetch_all(_RECORD_SQL, (list(_RECORD_KEYS),))
    return {r.get("key"): r.get("value") or "" for r in rows or []}


def _raw_record() -> dict[str, str]:
    """The four values as stored (``""`` when absent), to put back on a failed launch."""
    try:
        values = _fetch_record_values()
    except Exception:  # noqa: BLE001
        return {k: "" for k in _RECORD_KEYS}
    return {k: values.get(k, "") for k in _RECORD_KEYS}


def _read_record() -> _Record:
    try:
        values = _fetch_record_values()
    except Exception:  # noqa: BLE001 - the page must render without the store
        _log.debug("app_update: could not read the run record", exc_info=True)
        return _Record()
    return _Record(
        run_id=values.get(KEY_RUN_ID, ""),
        started_at=_parse_dt(values.get(KEY_STARTED)),
        target=values.get(KEY_TARGET, ""),
        audited_run_id=values.get(KEY_AUDITED, ""),
    )


def _save(updates: dict[str, str]) -> None:
    settings_store.put_settings(config.get_metadata_store(), updates)


# ------------------------------------------------------------------ status file


def _read_status_file() -> dict[str, Any] | None:
    """The updater's status file, validated; anything wrong reads as "missing"."""
    path = _state_dir() / STATUS_FILE_NAME
    try:
        with path.open("rb") as fh:
            raw = fh.read(STATUS_MAX_BYTES + 1)
    except OSError:
        return None  # absent, or unreadable (e.g. mode 0600 by mistake)
    if len(raw) > STATUS_MAX_BYTES:
        _log.debug("app_update: status file too large; ignored")
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        _log.debug("app_update: status file is not JSON; ignored")
        return None
    if not isinstance(data, dict) or data.get("schema") != 1:
        return None
    if not set(data) <= _FILE_KEYS:
        return None
    if data.get("phase") not in _FILE_PHASES:
        return None
    result, code = data.get("result"), data.get("code")
    if result is not None and result not in _FILE_RESULTS:
        return None
    if code is not None and code not in _FILE_CODES:
        return None
    return data


def _run_from_file(data: dict[str, Any]) -> AppUpdateRun | None:
    # Follow-up (P2): Web names ``log_file`` but never shows the updater log; a
    # read-only view of it is a later in-app update item (LUM-1088 register).
    fields = {k: v for k, v in data.items() if k != "schema"}
    try:
        return AppUpdateRun(**fields)
    except ValueError:
        _log.debug("app_update: status file has a bad field; ignored")
        return None


def _heartbeat_age(run: AppUpdateRun, now: datetime) -> timedelta:
    """How long since the updater last showed it is alive."""
    try:
        mtime = (_state_dir() / HEARTBEAT_FILE_NAME).stat().st_mtime
        return now - datetime.fromtimestamp(mtime, tz=timezone.utc)
    except OSError:
        pass
    seen = _parse_dt(run.updated_at) or _parse_dt(run.started_at)
    return now - seen if seen else timedelta.max


def _derive_run(rec: _Record, now: datetime) -> AppUpdateRun | None:
    """The run as Core reports it: record + status file + heartbeat."""
    if not rec.run_id or rec.started_at is None:
        return None
    data = _read_status_file()
    if data is not None and data.get("run_id") == rec.run_id:
        run = _run_from_file(data)
        if run is not None:
            if run.result is None and _heartbeat_age(run, now) > HEARTBEAT_STALE:
                _log.warning("app_update: heartbeat is stale at phase %s", run.phase)
                return run.model_copy(update={"code": "interrupted", "derived": True})
            return run
    # No usable file for this run: the updater has not started yet, or never did.
    base = {
        "run_id": rec.run_id,
        "target_version": rec.target,
        "started_at": rec.started_at.isoformat(),
        "phase": "starting",
    }
    if now - rec.started_at > STARTING_GRACE:
        return AppUpdateRun(
            **base,
            result="failed",
            code="launch_failed",
            finished_at=(rec.started_at + STARTING_GRACE).isoformat(),
            derived=True,
        )
    return AppUpdateRun(**base)


def _in_progress(run: AppUpdateRun | None) -> bool:
    return run is not None and run.result is None and run.code != "interrupted"


def run_in_progress() -> bool:
    """An update is starting or running (used by the graph toggle). Never raises."""
    try:
        return _in_progress(_derive_run(_read_record(), _now()))
    except Exception:  # noqa: BLE001
        _log.debug("app_update: run_in_progress failed", exc_info=True)
        return False


def update_unfinished() -> bool:
    """An update is running, or left its unfinished marker under 24 hours ago.

    An older marker is one a slow but successful ``make update`` left behind.
    """
    if run_in_progress():
        return True
    try:
        written = (_state_dir() / MARKER_FILE_NAME).stat().st_mtime
    except OSError:
        return False
    return time.time() - written < _MARKER_COUNTS_S


def read_run(now: datetime | None = None) -> AppUpdateRun | None:
    """The last run, always (the poll target). Audits a finished run once."""
    now = now or _now()
    run = _derive_run(_read_record(), now)
    audit_finished_run()
    return run


def _displayed(run: AppUpdateRun | None, now: datetime) -> AppUpdateRun | None:
    """Run display rule: what the Software updates card still shows."""
    if run is None:
        return None
    if run.result is None or run.result == "rollback_failed":
        return run  # running, or the household must act
    ended = _parse_dt(run.finished_at) or _parse_dt(run.updated_at) or _parse_dt(run.started_at)
    if ended is not None and now - ended <= FINISHED_SHOWN_FOR:
        return run
    return None


def _marker_exists() -> bool:
    return (_state_dir() / MARKER_FILE_NAME).exists()


def _previous_run_unresolved(run: AppUpdateRun | None) -> bool:
    """A rollback that failed, or an updater that died after the images moved, and
    the unfinished-update marker is still there (``update-in-progress``)."""
    if run is None:
        return False
    stuck = run.result == "rollback_failed" or (
        run.code == "interrupted" and run.phase in _PAST_PREFLIGHT
    )
    return stuck and _marker_exists()


# ------------------------------------------------------------------------ audit


def _audit(action: str, user_id: str, summary: dict) -> None:
    """One ``audit_log`` row; failures are logged, never raised. Never a secret."""
    try:
        from actions.audit import AuditEntry
        from actions.audit import write_audit

        write_audit(
            AuditEntry(
                action_name=action,
                connector="admin",
                mode="system",
                input_summary=json.dumps(summary, default=str),
                result_summary=json.dumps({}, default=str),
                executed_at=_now(),
                user_id=user_id,
            )
        )
    except Exception:
        _log.exception("app_update: audit write failed for %s", action)


def _finished_summary(run: AppUpdateRun) -> dict:
    return {
        "run_id": run.run_id,
        "result": run.result,
        "code": run.code,
        "from": run.from_version,
        "to": run.target_version,
        "snapshot_id": run.snapshot_id,
        "restored": run.restored,
    }


def audit_finished_run() -> None:
    """Write ``lumogis_update.finished`` once per run, from a terminal status file.

    Derived results (``interrupted``, ``launch_failed``) are shown, never audited:
    a laptop that slept makes the heartbeat stale and the updater may still finish.
    The module lock is the control: Core is one process (LUM-832), and the store has
    no transaction that would make check-and-write atomic.
    """
    with _audit_lock:
        rec = _read_record()
        if not rec.run_id or rec.audited_run_id == rec.run_id:
            return
        data = _read_status_file()
        if data is None or data.get("run_id") != rec.run_id or data.get("result") is None:
            return
        run = _run_from_file(data)
        if run is None:
            return
        _audit("lumogis_update.finished", "system", _finished_summary(run))
        try:
            _save({KEY_AUDITED: rec.run_id})
        except Exception:  # noqa: BLE001
            _log.exception("app_update: could not mark the run audited")


# --------------------------------------------------------------------- manifest


@dataclass(frozen=True)
class _Step:
    id: str
    introduced_in: str
    text: str
    doc: str


@dataclass(frozen=True)
class _Manifest:
    version: str
    compose_fingerprint: str
    min_in_app_from: str
    health_timeout_sec: int
    manual_steps: tuple[_Step, ...]


def _repo_path_prefix() -> str:
    return f"/{update_check._repo()}/"


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_doc_url(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "github.com"
        and parsed.path.startswith("/lumogis/lumogis/")
    )


def _validate_manifest(raw: Any, version: str) -> _Manifest:
    """The same rules as ``build_release_compose.py --check``; any failure raises."""
    bad = _ManifestError("manifest_invalid")
    if not isinstance(raw, dict):
        raise bad
    allowed = {
        "schema",
        "version",
        "compose_fingerprint",
        "min_in_app_from",
        "health_timeout_sec",
        "manual_steps",
    }
    if not set(raw) <= allowed or raw.get("schema") != 1 or not _is_int(raw.get("schema")):
        raise bad
    target = _version(version)
    if raw.get("version") != version or target is None:
        raise bad
    fingerprint = raw.get("compose_fingerprint")
    if not isinstance(fingerprint, str) or not _FINGERPRINT_RE.match(fingerprint):
        raise bad
    min_from = raw.get("min_in_app_from")
    if not isinstance(min_from, str) or not VERSION_RE.match(min_from):
        raise bad
    if Version(min_from) > target:
        raise bad
    timeout = raw.get("health_timeout_sec", DEFAULT_HEALTH_TIMEOUT_SEC)
    if not _is_int(timeout) or not 120 <= timeout <= 3600:
        raise bad
    steps_raw = raw.get("manual_steps", [])
    if not isinstance(steps_raw, list):
        raise bad
    steps: list[_Step] = []
    seen: set[str] = set()
    for item in steps_raw:
        if not isinstance(item, dict) or set(item) != {"id", "introduced_in", "text", "doc"}:
            raise bad
        sid, intro, text, doc = item["id"], item["introduced_in"], item["text"], item["doc"]
        if not isinstance(sid, str) or not _STEP_ID_RE.match(sid) or sid in seen:
            raise bad
        if not isinstance(intro, str) or not VERSION_RE.match(intro) or Version(intro) > target:
            raise bad
        if not isinstance(text, str) or not 1 <= len(text) <= 400:
            raise bad
        if not _valid_doc_url(doc):
            raise bad
        seen.add(sid)
        steps.append(_Step(sid, intro, text, doc))
    return _Manifest(version, fingerprint, min_from, timeout, tuple(steps))


def fetch_manifest(url: str) -> dict:
    """Download and parse the manifest. Module-level so tests and the live proof replace it.

    Raises ``httpx`` errors (unreachable, timeout, bad status) and ``ValueError``
    (too large, not JSON); :func:`_load_manifest` maps them to refusal codes. The URL
    was checked by the caller; redirects (to GitHub's download host) are followed.
    """
    with httpx.stream(
        "GET",
        url,
        headers={"User-Agent": "lumogis-update-check"},
        timeout=httpx.Timeout(MANIFEST_TIMEOUT_SEC),
        follow_redirects=True,
    ) as resp:
        resp.raise_for_status()
        body = read_capped_body(resp, max_bytes=MANIFEST_MAX_BYTES, deadline=None)
    return json.loads(body)


# tag -> (expires monotonic, manifest or the refusal code that was cached)
_manifest_cache: dict[str, tuple[float, _Manifest | str]] = {}


def _clear_caches_for_tests() -> None:
    _manifest_cache.clear()


def _asset_url(payload: dict, tag: str) -> str | None:
    """The manifest's download URL from the release payload, or None when absent.

    Raises ``manifest_invalid`` when the asset is there but its URL is not the
    release's own download path on github.com over https.
    """
    for asset in payload.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == MANIFEST_ASSET:
            url = asset.get("browser_download_url")
            parsed = urlparse(url) if isinstance(url, str) else None
            prefix = f"{_repo_path_prefix()}releases/download/{tag}/"
            if (
                parsed is None
                or parsed.scheme != "https"
                or parsed.hostname != "github.com"
                or not parsed.path.startswith(prefix)
            ):
                raise _ManifestError("manifest_invalid")
            return url
    return None


def _load_manifest(payload: dict, version: str) -> _Manifest:
    """The validated manifest of the release, cached; raises :class:`_ManifestError`."""
    tag = str(payload.get("tag_name") or "").strip()
    url = _asset_url(payload, tag)
    if url is None:
        raise _ManifestError("no_manifest")
    with _manifest_lock:  # single-flight: two admins on a cold cache make one request
        cached = _manifest_cache.get(tag)
        if cached is not None and time.monotonic() < cached[0]:
            if isinstance(cached[1], str):
                raise _ManifestError(cached[1])
            return cached[1]
        try:
            manifest = _validate_manifest(fetch_manifest(url), version)
        except _ManifestError as exc:
            _log.warning("app_update: manifest is invalid")
            _manifest_cache[tag] = (time.monotonic() + MANIFEST_FAILURE_TTL_SEC, exc.code)
            raise
        except ValueError as exc:  # not JSON, too large
            _log.warning("app_update: manifest could not be read (%s)", exc.__class__.__name__)
            _manifest_cache[tag] = (
                time.monotonic() + MANIFEST_FAILURE_TTL_SEC,
                "manifest_invalid",
            )
            raise _ManifestError("manifest_invalid") from exc
        except Exception as exc:  # noqa: BLE001 - network, status, anything else
            _log.warning("app_update: manifest download failed (%s)", exc.__class__.__name__)
            _manifest_cache[tag] = (
                time.monotonic() + MANIFEST_FAILURE_TTL_SEC,
                "manifest_unavailable",
            )
            raise _ManifestError("manifest_unavailable") from exc
        _manifest_cache[tag] = (time.monotonic() + MANIFEST_TTL_SEC, manifest)
        return manifest


# ------------------------------------------------------------------ eligibility


def _compose_files_pin_an_image() -> bool:
    """A Lumogis service pinned by ``image:`` (tag or digest), ``extends:``, or any
    ``include:`` in the override or a ``COMPOSE_FILE`` entry other than the release
    file. Conservative: the scan does not follow includes, and an unreadable file counts."""
    root = PROJECT.resolve()
    release = _compose_path().resolve()
    paths: list[Path] = [PROJECT / "docker-compose.override.yml"]
    compose_file = host_env.read_key("COMPOSE_FILE", _env_path()) or ""
    for entry in re.split(r"[:;]", compose_file):
        if entry.strip():
            paths.append(PROJECT / entry.strip())
    seen: set[Path] = set()
    for path in paths:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved == release or resolved in seen or not resolved.is_relative_to(root):
            continue  # the release file itself; or a file outside the install folder
        seen.add(resolved)
        if not resolved.is_file():
            continue
        try:
            doc = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            return True
        if not isinstance(doc, dict):
            return True
        if "include" in doc:
            return True
        services = doc.get("services") or {}
        if not isinstance(services, dict):
            return True
        for name in LUMOGIS_SERVICES:
            svc = services.get(name)
            if isinstance(svc, dict) and ("image" in svc or "extends" in svc):
                return True
    return False


def _refusal(code: str, **extra: Any) -> AppUpdateRefusal:
    return AppUpdateRefusal(code=code, **extra)  # type: ignore[arg-type]


@dataclass(frozen=True)
class _Assessment:
    latest: str | None = None
    release_url: str | None = None
    notes: str | None = None
    notes_truncated: bool = False
    available: bool = False
    refusal: AppUpdateRefusal | None = None
    manifest: _Manifest | None = None


def _notes(payload: dict) -> tuple[str | None, bool]:
    body = payload.get("body")
    if not isinstance(body, str) or not body.strip():
        return None, False
    # The Release body ends with a CI line that is not for households.
    kept = [ln for ln in body.splitlines() if not ln.lstrip().startswith("Release checks:")]
    text = "\n".join(kept).strip()
    if len(text) > NOTES_MAX_CHARS:
        return text[:NOTES_MAX_CHARS], True
    return text, False


def _local_refusal(run: AppUpdateRun | None, now: datetime) -> AppUpdateRefusal | None:
    """The checks that need no GitHub data, in the documented order."""
    if _in_progress(run):
        return _refusal("in_progress")
    if _previous_run_unresolved(run):
        return _refusal("previous_run_unresolved")
    kind = graph_toggle.install_kind(_compose_path())
    if kind != "release":
        return _refusal("checkout" if kind == "checkout" else "install_unknown")
    if not auth.auth_enabled():
        return _refusal("auth_off")
    pinned = host_env.read_key("LUMOGIS_VERSION", _env_path())
    if pinned is not None and pinned.strip() not in ("", "release"):
        return _refusal("version_pinned")
    if _compose_files_pin_an_image():
        return _refusal("image_pinned")
    if not backup_status.backups_enabled():
        return _refusal("backups_off")
    # Over as soon as Core was recreated, the last step of every sequence. The graph's
    # window alone would refuse for up to 35 minutes after a finished Turn on (LUM-1141).
    changing = compose_toggle.in_flight(now)
    if "graph" in changing:
        return _refusal("graph_busy")
    if changing:
        return _refusal("part_busy")
    if not graph_toggle.stack_control_reachable():
        return _refusal("no_stack_control")
    return None


def _assess(now: datetime) -> _Assessment:
    payload = update_check.latest_release_payload()
    if payload is None:
        return _Assessment()
    tag = str(payload.get("tag_name") or "").strip()
    latest = update_check._normalize_tag(tag) if tag else ""
    current, newest = _version(CORE_VERSION), _version(latest)
    release_url = payload.get("html_url") if isinstance(payload.get("html_url"), str) else None
    if not latest or newest is None or current is None or newest <= current:
        return _Assessment(latest=latest or None, release_url=release_url)
    notes, truncated = _notes(payload)
    shown = {
        "latest": latest,
        "release_url": release_url,
        "notes": notes,
        "notes_truncated": truncated,
        "available": True,
    }
    refusal = _local_refusal(_derive_run(_read_record(), now), now)
    if refusal is not None:
        return _Assessment(**shown, refusal=refusal)
    if not VERSION_RE.match(latest):
        return _Assessment(**shown, refusal=_refusal("manifest_invalid"))
    try:
        manifest = _load_manifest(payload, latest)
    except _ManifestError as exc:
        return _Assessment(**shown, refusal=_refusal(exc.code))
    current_text = CORE_VERSION
    if Version(current_text) < Version(manifest.min_in_app_from):
        return _Assessment(
            **shown, refusal=_refusal("too_old", min_version=manifest.min_in_app_from)
        )
    due = [
        s
        for s in manifest.manual_steps
        if Version(current_text) < Version(s.introduced_in) <= newest
    ]
    if due:
        return _Assessment(
            **shown,
            refusal=_refusal(
                "manual_steps",
                manual_steps=[
                    AppUpdateManualStep(
                        id=s.id, introduced_in=s.introduced_in, text=s.text, doc_url=s.doc
                    )
                    for s in due
                ],
            ),
        )
    local_fp = _local_fingerprint()
    if local_fp != manifest.compose_fingerprint:
        return _Assessment(**shown, refusal=_refusal("compose_changed"))
    return _Assessment(**shown, manifest=manifest)


def _local_fingerprint() -> str | None:
    from services import compose_freshness

    try:
        return compose_freshness.release_fingerprint(_compose_path())
    except OSError:
        return None


def build_state(now: datetime | None = None) -> AdminAppUpdateState:
    """The state the panel renders. Never raises for GitHub or stack-control problems."""
    now = now or _now()
    assessment = _assess(now)
    run = _displayed(_derive_run(_read_record(), now), now)
    return AdminAppUpdateState(
        current_version=CORE_VERSION,
        latest_version=assessment.latest,
        release_url=assessment.release_url,
        notes_markdown=assessment.notes,
        notes_truncated=assessment.notes_truncated,
        can_update=assessment.available
        and assessment.refusal is None
        and assessment.manifest is not None,
        refusal=assessment.refusal,
        run=run,
    )


# ------------------------------------------------------------------------ start


def _launch_failed_audit(run_id: str, actor: str, target: str, code: str) -> None:
    _audit(
        "lumogis_update.finished",
        actor,
        {
            "run_id": run_id,
            "result": "failed",
            "code": code,
            "from": CORE_VERSION,
            "to": target,
            "snapshot_id": None,
            "restored": False,
        },
    )


def start(target_version: str, *, actor: str) -> str:
    """Check, record, audit and ask stack-control to launch the updater; return ``run_id``.

    Order matters: the state folder, the full run record and the ``started`` audit
    row all exist **before** stack-control is called, so the updater's backup holds
    them and a restore cannot erase them. Raises :class:`Refused`,
    :class:`InProgress`, :class:`TargetChanged` or :class:`LaunchFailed`.
    """
    with _start_lock:
        now = _now()
        assessment = _assess(now)
        refusal = assessment.refusal
        if refusal is not None:
            if refusal.code == "in_progress":
                raise InProgress()
            raise Refused(refusal.code)
        if not assessment.available or assessment.latest != target_version:
            raise TargetChanged(assessment.latest)
        manifest = assessment.manifest
        if manifest is None:  # cannot happen without a refusal; fail closed
            raise Refused("manifest_unavailable")

        state_dir = _state_dir()
        try:
            state_dir.mkdir(mode=0o755, exist_ok=True)
            # A folder, not a file: the updater (root) writes it, and the household
            # must be able to read the status file and remove the marker by hand.
            os.chmod(state_dir, 0o755)  # nosec B103
        except OSError as exc:
            _log.warning("app_update: cannot create the state folder (%s)", exc.__class__.__name__)
            raise LaunchFailed("launch_failed", "state_folder") from exc

        run_id = secrets.token_hex(8)
        previous = _raw_record()
        _save(
            {
                KEY_RUN_ID: run_id,
                KEY_STARTED: now.isoformat(),
                KEY_TARGET: target_version,
            }
        )
        _audit(
            "lumogis_update.started",
            actor,
            {"run_id": run_id, "from": CORE_VERSION, "to": target_version},
        )
        body = {
            "target_version": target_version,
            "run_id": run_id,
            "health_timeout_sec": manifest.health_timeout_sec,
        }
        try:
            response = stack_control.post("/update/start", json=body, timeout=LAUNCH_TIMEOUT)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # Nothing was sent: put the record back (the full set, so the earlier
            # run is never audited twice) and say the helper is not there.
            _restore(previous)
            _launch_failed_audit(run_id, actor, target_version, "no_stack_control")
            raise LaunchFailed("no_stack_control") from exc
        except Exception:  # noqa: BLE001 - sent, answer lost: read_run follows the file
            _log.warning("app_update: the launch answer was lost; following the status file")
            return run_id

        if stack_control.is_outdated(response):
            _restore(previous)
            _launch_failed_audit(run_id, actor, target_version, "launch_failed")
            raise LaunchFailed("launch_failed", "stack_control_outdated")
        detail: str | None = None
        ok = False
        if response.status_code == 200:
            try:
                answer = response.json()
            except ValueError:
                answer = None
            if isinstance(answer, dict):
                ok = answer.get("ok") is True
                code = answer.get("code")
                detail = code if isinstance(code, str) else None
        if ok:
            return run_id
        _restore(previous)
        if detail == "busy":
            _launch_failed_audit(run_id, actor, target_version, "in_progress")
            raise InProgress()
        _launch_failed_audit(run_id, actor, target_version, "launch_failed")
        raise LaunchFailed("launch_failed", detail)


def _restore(previous: dict[str, str]) -> None:
    try:
        _save(previous)
    except Exception:  # noqa: BLE001
        _log.exception("app_update: could not restore the run record")


__all__ = [
    "InProgress",
    "LaunchFailed",
    "Refused",
    "TargetChanged",
    "audit_finished_run",
    "build_state",
    "fetch_manifest",
    "read_run",
    "run_in_progress",
    "start",
]
