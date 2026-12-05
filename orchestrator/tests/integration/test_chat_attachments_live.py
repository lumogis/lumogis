# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A file or photo attached in a chat, end to end, on the live backends (LUM-1017).

Member A attaches a letter, sends a turn, and the letter is filed in the Library; member B
can reach none of it. This is the real thing where the unit tests use a scratch database:
the live Postgres (every migration applied), the live Qdrant, the real read worker thread,
the real ``ingest_upload`` handler and the real routes through ``TestClient``.

Only two seams are replaced, and neither is the thing under test:

* the chat model: a recording stub answers (a pulled chat model is not part of this lane;
  CI has no Ollama, ADR 257). The stub's recorded prompt is how the test proves the
  letter text reached the model.
* the vector embedder: ``_paperless_live_stores`` hash embedder, so no model is needed.
  Nothing here asserts search relevance.

The PNG case needs the ``tesseract`` binary (CI installs it): without it the photo cannot
be read, so that case skips with a reason (fails under ``GITHUB_ACTIONS``). The ``.txt``
case holds the same flow with no OCR and always runs.

Skips, like the rest of this lane, when no Postgres/Qdrant is reachable
(``LUMOGIS_REQUIRE_INTEGRATION_DB=1`` makes that fatal in CI). The vision half of the
feature (a model that looks at the picture) is ``test_chat_attachments_vision_live.py``.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from models.llm import LLMEvent
from models.llm import LLMResponse
from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont

import config

LETTER = "Please reply by 12 March"
CHAT_MODEL = "attach-live-chat"
STUB_ANSWER = "You need to reply by 12 March."

_MODELS_YAML = f"""
models:
  {CHAT_MODEL}:
    adapter: openai
    model: stub-chat
    base_url: http://ollama:11434/v1
    tools: false
    vision: false
    context_budget: 8192
"""

_FONT_CANDIDATES = (
    "DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)


# ── shared with the vision lane (plain functions: importing a fixture trips ruff F811) ──


def letter_png(text: str = LETTER) -> bytes:
    """The letter as a PNG: big black text on white, readable by Tesseract and by a vision model."""
    font = None
    for candidate in _FONT_CANDIDATES:
        try:
            font = ImageFont.truetype(candidate, 64)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default(size=64)
    img = Image.new("RGB", (1200, 220), "white")
    ImageDraw.Draw(img).text((40, 70), text, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def require_tesseract() -> None:
    """Fail in CI (it installs the binary), skip anywhere else, when Tesseract is missing."""
    if tesseract_available():
        return
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail("the tesseract binary must be installed in CI")
    pytest.skip("tesseract binary not installed - the photo cannot be read")


def squash(text: str | None) -> str:
    """Lower-case with single spaces, so an OCR line break does not hide a match."""
    return " ".join((text or "").lower().split())


class RecordingChat:
    """The ``LLMProvider`` port: records every request and answers with ``answer``."""

    def __init__(self, answer: str = STUB_ANSWER) -> None:
        self.answer = answer
        self.calls: list[dict] = []

    def chat(self, messages, tools=None, system=None, max_tokens=4096):
        self.calls.append({"messages": [dict(m) for m in messages], "system": system})
        return LLMResponse(text=self.answer)

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, thinking=False):
        self.calls.append({"messages": [dict(m) for m in messages], "system": system})
        yield LLMEvent(type="text", content=self.answer)
        yield LLMEvent(type="end", stop_reason="stop")

    def prompt_text(self) -> str:
        """Everything the last request carried, flattened (the system text and every message)."""
        call = self.calls[-1]
        parts = [str(call["system"] or "")]
        for m in call["messages"]:
            c = m.get("content")
            parts.append(c if isinstance(c, str) else json.dumps(c))
        return "\n".join(parts)


@dataclass
class Live:
    """Two members, the app and the live stores, wired for one test."""

    client: TestClient
    store: object
    vector_store: object
    provider: object | None
    a: str
    b: str

    @staticmethod
    def hdr(user: str) -> dict[str, str]:
        from auth import mint_access_token

        return {"Authorization": f"Bearer {mint_access_token(user, 'user')}"}

    def upload(self, user: str, name: str, data: bytes, ctype: str) -> str:
        r = self.client.post(
            "/api/v1/chat/attachments",
            headers=self.hdr(user),
            files={"file": (name, data, ctype)},
        )
        assert r.status_code == 202, r.text
        return r.json()["attachment_id"]

    def wait_read(self, user: str, attachment_id: str, timeout: float = 90.0) -> dict:
        """Poll the attachment until the read worker is done with it."""
        deadline = time.monotonic() + timeout
        while True:
            r = self.client.get(f"/api/v1/chat/attachments/{attachment_id}", headers=self.hdr(user))
            assert r.status_code == 200, r.text
            body = r.json()
            if body["status"] != "reading":
                return body
            assert time.monotonic() < deadline, f"attachment still reading after {timeout}s"
            time.sleep(0.25)

    def turn(
        self,
        user: str,
        chat: str,
        text: str,
        attachment_ids: list[str],
        *,
        stream: bool = False,
        model: str = CHAT_MODEL,
    ):
        return self.client.post(
            "/api/v1/chat/completions",
            headers=self.hdr(user),
            json={
                "model": model,
                "stream": stream,
                "messages": [{"role": "user", "content": text}],
                "conversation_id": chat,
                "user_message_id": str(uuid.uuid4()),
                "attachment_ids": attachment_ids,
            },
        )

    def attachment_row(self, attachment_id: str) -> dict:
        return self.store.fetch_one(
            "SELECT * FROM chat_attachments WHERE id = %s::uuid", (attachment_id,)
        )

    def conversation(self, user: str, chat: str):
        return self.client.get(f"/api/v1/conversations/{chat}", headers=self.hdr(user))

    def run_ingest_jobs(self) -> None:
        """Run this test's own pending jobs through the real worker tick, and nobody else's.

        ``claim_next`` takes the oldest pending job of anyone, and this database is shared with
        every other test in the lane, so the claim is narrowed to the two test members.
        """
        from services import batch_queue as bq

        store, users = self.store, [self.a, self.b]

        def claim_mine(worker_id: str):
            row = store.fetch_one(
                "UPDATE user_batch_jobs SET status = 'running', started_at = NOW(), "
                "worker_id = %s WHERE id = (SELECT id FROM user_batch_jobs "
                "WHERE status = 'pending' AND user_id = ANY(%s) ORDER BY id LIMIT 1 "
                "FOR UPDATE SKIP LOCKED) "
                "RETURNING id, user_id, kind, payload, attempt, enqueued_at",
                (worker_id, users),
            )
            if not row:
                return None
            payload = row["payload"]
            return bq.ClaimedJob(
                id=int(row["id"]),
                user_id=str(row["user_id"]),
                kind=str(row["kind"]),
                payload=json.loads(payload) if isinstance(payload, str) else dict(payload),
                attempt=int(row["attempt"]),
                enqueued_at=row["enqueued_at"],
            )

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(bq, "claim_next", claim_mine)
            for _ in range(10):
                if not bq._run_one_tick("attachments-live"):
                    break

    def forget(self) -> None:
        """Remove everything the two members left behind (best effort, nothing else is touched)."""
        from tests.integration._paperless_live_stores import DOCUMENTS

        users = [self.a, self.b]
        for user in users:
            try:
                self.vector_store.delete_where(
                    DOCUMENTS, {"must": [{"key": "user_id", "match": {"value": user}}]}
                )
            except Exception:  # noqa: BLE001 - cleanup must not mask the test's own failure
                pass
        for sql in (
            "DELETE FROM user_batch_jobs WHERE user_id = ANY(%s)",
            "DELETE FROM chat_attachments WHERE user_id = ANY(%s)",
            "DELETE FROM web_conversations WHERE user_id = ANY(%s)",
            "DELETE FROM file_index WHERE user_id = ANY(%s)",
        ):
            try:
                self.store.execute(sql, (users,))
            except Exception:  # noqa: BLE001
                pass


def _keep_real_enqueue(monkeypatch) -> None:
    """Put the real ``batch_queue.enqueue`` back where ``tests/conftest.py`` stubbed it.

    The autouse ``_stub_lifespan_batch_enqueue`` swaps ``enqueue`` for ``lambda: 1`` in every
    module not named in its ``_BATCH_QUEUE_REAL_TEST_FILES``. A turn with an attachment
    enqueues the Library job inside ``begin_turn``, so with the stub it would write no row and
    ``bind_for_turn`` would fail looking the job up. Listing this module and its vision twin
    in that set makes this a no-op (the check below sees the real function and returns).
    """
    from services import batch_queue as bq

    if getattr(bq.enqueue, "__module__", None) == bq.__name__:
        return

    def enqueue(*, user_id, kind, payload, run_after=None) -> int:
        _, payload_model = bq._handlers[kind]
        raw = payload.model_dump() if hasattr(payload, "model_dump") else dict(payload)
        validated = payload_model.model_validate(raw)
        row = config.get_metadata_store().fetch_one(
            bq._ENQUEUE_SQL,
            (
                user_id,
                kind,
                json.dumps(validated.model_dump()),
                run_after or datetime.now(timezone.utc),
            ),
        )
        return int(row["id"])

    monkeypatch.setattr(bq, "enqueue", enqueue)


def open_live(
    live_stores, monkeypatch, tmp_path: Path, *, provider, models_yaml: str = _MODELS_YAML
) -> Iterator[Live]:
    """Wire the app to the live stores for one test; ``provider`` None keeps the real model."""
    import services.memory as memory_mod

    ms, vs = live_stores
    try:
        ms.fetch_one("SELECT 1 FROM chat_attachments LIMIT 1")
    except Exception as exc:  # noqa: BLE001
        from tests.integration._pgguard import require_postgres

        require_postgres(exc, what="Postgres with migration 091 (chat attachments) applied")

    monkeypatch.setenv("WORKSPACE_PATH", str(tmp_path / "workspace"))
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(tmp_path / "uploads"))
    models = tmp_path / "models.yaml"
    models.write_text(models_yaml)
    monkeypatch.setenv("MODELS_CONFIG", str(models))
    monkeypatch.setattr(config, "_models_config", None)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "chat-attachments-live-secret-do-not-use")
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    # Memory recall is a Qdrant collection this lane does not seed; it is not under test.
    monkeypatch.setattr(memory_mod, "retrieve_context", lambda *a, **k: [])
    if provider is not None:
        monkeypatch.setattr(config, "get_llm_provider", lambda model, user_id=None: provider)

    _keep_real_enqueue(monkeypatch)
    import main

    tag = uuid.uuid4().hex[:10]
    live = Live(
        client=TestClient(main.app),  # no lifespan: nothing here needs start-up state
        store=ms,
        vector_store=vs,
        provider=provider,
        a=f"it-att-a-{tag}",
        b=f"it-att-b-{tag}",
    )
    try:
        yield live
    finally:
        live.forget()


@pytest.fixture
def live(live_stores, monkeypatch, tmp_path) -> Iterator[Live]:
    yield from open_live(live_stores, monkeypatch, tmp_path, provider=RecordingChat())


# ── the test ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "filename", "ctype"),
    [
        pytest.param("png", "letter.png", "image/png", id="photo-of-a-letter"),
        pytest.param("txt", "letter.txt", "text/plain", id="text-file"),
    ],
)
def test_attached_letter_is_read_answered_filed_and_private_to_its_owner(
    live, kind, filename, ctype
):
    if kind == "png":
        require_tesseract()
        data = letter_png()
    else:
        data = (LETTER + ".\n").encode()

    # 1. A attaches the letter; the read worker makes it ready, with its text.
    att = live.upload(live.a, filename, data, ctype)
    polled = live.wait_read(live.a, att)
    assert polled["status"] == "ready", polled
    assert polled["has_text"] is True
    assert "12 march" in squash(live.attachment_row(att)["text"])

    # 2. A asks about it in a new chat: the answer is saved and the letter reached the model.
    chat = str(uuid.uuid4())
    r = live.turn(live.a, chat, "When do I have to reply?", [att])
    assert r.status_code == 200, r.text
    assert r.json()["message"]["content"] == STUB_ANSWER
    assert [x["attachment_id"] for x in r.json()["lumogis"]["attachments"]] == [att]
    assert "12 march" in squash(live.provider.prompt_text())
    got = live.conversation(live.a, chat)
    assert got.status_code == 200, got.text
    roles = [(m["role"], m["status"]) for m in got.json()["messages"]]
    assert roles == [("user", "complete"), ("assistant", "complete")]
    assert got.json()["messages"][1]["content"] == STUB_ANSWER

    # 3. The ingest_upload job the turn queued reaches done, and the letter is a Library document.
    job_id = live.attachment_row(att)["ingest_job_id"]
    assert job_id is not None
    live.run_ingest_jobs()
    job = live.store.fetch_one(
        "SELECT kind, status, error FROM user_batch_jobs WHERE id = %s", (job_id,)
    )
    assert (job["kind"], job["status"]) == ("ingest_upload", "done"), job

    # 4. The chat now shows the attachment as kept, with a document id A can open.
    got = live.conversation(live.a, chat)
    user_msg = got.json()["messages"][0]
    (chip,) = user_msg["attachments"]
    assert chip["attachment_id"] == att and chip["filename"] == filename
    assert chip["library"] == "kept", chip
    doc_id = chip["document_id"]
    assert isinstance(doc_id, int)
    assert (
        live.client.get(f"/api/v1/documents/{doc_id}", headers=live.hdr(live.a)).status_code == 200
    )

    # 5. Member B reaches none of it: the document, the attachment routes, the chat.
    hb = live.hdr(live.b)
    assert live.client.get(f"/api/v1/documents/{doc_id}", headers=hb).status_code == 404
    assert live.client.get(f"/api/v1/chat/attachments/{att}", headers=hb).status_code == 404
    assert live.client.delete(f"/api/v1/chat/attachments/{att}", headers=hb).status_code == 404
    assert live.client.post(f"/api/v1/chat/attachments/{att}/retry", headers=hb).status_code == 404
    assert live.conversation(live.b, chat).status_code == 404
    # ... nor can B borrow A's attachment or write into A's chat.
    assert live.turn(live.b, chat, "What does it say?", [att]).status_code == 404
    assert live.turn(live.b, chat, "Hello?", []).status_code == 404
    # A is unaffected by all of that.
    assert live.conversation(live.a, chat).status_code == 200
    assert live.attachment_row(att)["user_id"] == live.a
