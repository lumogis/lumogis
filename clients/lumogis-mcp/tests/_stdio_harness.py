# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Shared subprocess stdio harness for lumogis-mcp tests (LUM-292 / LUM-299)."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time

import uvicorn

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
ORCHESTRATOR = REPO_ROOT / "orchestrator"


class StdioTokenStore:
    """Minimal mcp_tokens metadata store for stdio bridge tests (no orchestrator.tests import)."""

    def __init__(self) -> None:
        self.tokens: dict[str, dict] = {}

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        pass

    @staticmethod
    def _norm(query: str) -> str:
        return " ".join(query.split()).lower()

    def transaction(self):
        from contextlib import contextmanager

        @contextmanager
        def _noop():
            yield

        return _noop()

    def execute(self, query: str, params: tuple | None = None) -> None:
        from datetime import datetime
        from datetime import timezone

        q = self._norm(query)
        p = params or ()
        if q.startswith("insert into mcp_tokens"):
            token_id, user_id, token_prefix, token_hash, label, scopes = p
            self.tokens[token_id] = {
                "id": token_id,
                "user_id": user_id,
                "token_prefix": token_prefix,
                "token_hash": token_hash,
                "label": label,
                "scopes": scopes,
                "created_at": datetime.now(timezone.utc),
                "last_used_at": None,
                "expires_at": None,
                "revoked_at": None,
            }
            return
        if q.startswith("update mcp_tokens set last_used_at = now() where id = %s"):
            (tid,) = p
            row = self.tokens.get(tid)
            if row is not None:
                row["last_used_at"] = datetime.now(timezone.utc)

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        q = self._norm(query)
        p = params or ()
        if "count" in q:
            return {"n": 1}
        if q.startswith(
            "select t.*, u.id as owner_id, u.disabled as owner_disabled "
            "from mcp_tokens t left join users u on u.id = t.user_id "
            "where t.token_prefix = %s and t.revoked_at is null"
        ):
            # ``mcp_tokens.verify`` (LUM-885) joins the owner's ``users`` row and
            # rejects a token whose owner is missing or disabled. These tests
            # exercise the transport, not the owner check: every owner is active.
            (prefix,) = p
            for row in self.tokens.values():
                if row["token_prefix"] == prefix and row["revoked_at"] is None:
                    return {**row, "owner_id": row["user_id"], "owner_disabled": False}
            return None
        if q.startswith("select * from mcp_tokens where id = %s"):
            (tid,) = p
            row = self.tokens.get(tid)
            return dict(row) if row else None
        return None

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        return []


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_uvicorn(app, port: int) -> uvicorn.Server:
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)

    def _run() -> None:
        server.run()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    for _ in range(1200):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return server
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"uvicorn did not start on port {port}")


def stop_uvicorn(server: uvicorn.Server) -> None:
    server.should_exit = True
    time.sleep(0.2)


def apply_stdio_fast_start_env(monkeypatch) -> None:
    """Env overrides shared by in-process Core uvicorn stdio integration tests."""
    # Connected AI apps are off unless turned on; these tests are the connection.
    monkeypatch.setenv("LUMOGIS_MCP_ENABLED", "true")
    monkeypatch.setenv("GRAPH_MODE", "disabled")
    monkeypatch.setenv("RERANKER_BACKEND", "none")
    monkeypatch.setenv("LUMOGIS_DEFER_LIBRARY_INDEX", "1")
    monkeypatch.setenv("CAPABILITY_SERVICE_URLS", "")
    monkeypatch.setenv("BATCH_QUEUE_ENABLED", "false")
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "false")


def stub_orchestrator_lifespan_for_stdio(monkeypatch) -> None:
    """Mirror orchestrator ``tests/conftest.py`` lifespan stubs for in-process uvicorn."""
    apply_stdio_fast_start_env(monkeypatch)
    # These tests run Core as the synthetic ``default`` user (AUTH_ENABLED=false); the
    # product always requires sign-in, so that mode needs the test seam (LUM-31).
    monkeypatch.setattr("auth._env_switch_for_tests", True)
    # main(post_bootstrap=...) since LUM-1009's in-app second remap pass.
    monkeypatch.setattr("db_default_user_remap.main", lambda *_args, **_kwargs: 0)
    # LUM-970's data-folder mount check refuses a start against this throwaway
    # workspace; the orchestrator suite stubs it the same way (orchestrator/tests/conftest.py).
    monkeypatch.setattr("services.data_folders.enforce_data_folders", lambda: None)
    monkeypatch.setattr("services.users.bootstrap_if_empty", lambda: None)
    monkeypatch.setattr("services.ingest.enqueue_initial_ingest_scan", lambda: False)
    monkeypatch.setattr("services.batch_queue.enqueue", lambda **_kwargs: 1)
    monkeypatch.setattr("services.batch_queue.reset_stuck", lambda **_kwargs: 0)
    monkeypatch.setattr("services.ingest.start_watcher", lambda *args, **kwargs: None)
    monkeypatch.setattr("services.ingest.stop_watcher", lambda: None)
    monkeypatch.setattr("services.ingest.start_ingest_path_watchers", lambda *args, **kwargs: None)
    monkeypatch.setattr("services.ingest.stop_ingest_path_watchers", lambda: None)
    monkeypatch.setattr("services.ingest.schedule_inbox_poll", lambda: None)
    monkeypatch.setattr("services.ingest.unschedule_inbox_poll", lambda: None)
    monkeypatch.setattr("signals.start_all", lambda: None)
    monkeypatch.setattr("services.notifications.migrate_webpush_prefs.run_if_needed", lambda: None)

    class _SchedulerStub:
        def start(self) -> None:
            pass

        def add_job(self, *args, **kwargs) -> None:
            pass

        def shutdown(self, wait: bool = True) -> None:
            pass

    monkeypatch.setattr("config.get_scheduler", lambda: _SchedulerStub())

    def _fast_embedding(state) -> bool:
        state.embedding_ready = True
        return True

    monkeypatch.setattr("services.embedding_readiness.try_activate_embedding", _fast_embedding)


def mcp_stdio_roundtrip(env: dict, messages: list[dict], timeout: float = 30.0) -> list[dict]:
    """Run ``lumogis-mcp`` and exchange newline-delimited JSON-RPC messages."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "lumogis_mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        bufsize=1,
    )
    assert proc.stdin is not None and proc.stdout is not None
    responses: list[dict] = []
    try:
        for msg in messages:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            if "method" in msg and not msg["method"].startswith("notifications/"):
                line = proc.stdout.readline()
                if not line:
                    stderr = proc.stderr.read() if proc.stderr else ""
                    raise RuntimeError(f"bridge exited early: {stderr}")
                responses.append(json.loads(line))
        return responses
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
