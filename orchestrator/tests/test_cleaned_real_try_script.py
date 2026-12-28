# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``scripts/eval/cleaned_real_try.py`` leaves the test member's Library as it found it."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "eval" / "cleaned_real_try.py"
_spec = importlib.util.spec_from_file_location("cleaned_real_try", _PATH)
assert _spec and _spec.loader
real_try = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(real_try)

NAME, TEXT = "school.txt", "Dear parents,\nthe trip is on Monday."


def _doc(doc_id, name=NAME, text=TEXT, status="indexed"):
    return {
        "document_id": doc_id,
        "display_name": name,
        "status": status,
        "file_hash": hashlib.sha256(text.encode()).hexdigest(),
    }


class _Lumogis(real_try.Lumogis):
    """``looks`` is what each look at the Library finds; the last one stays."""

    def __init__(self, *looks):
        super().__init__("http://x")
        self.looks = list(looks)
        self.deleted: list[str] = []
        self.calls: list[str] = []

    def call(self, method, path, body=None, **kw):
        self.calls.append(f"{method} {path}")
        if path.startswith("/api/v1/documents?"):
            docs = self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]
            self.now = docs
            return 200, json.dumps({"documents": docs})
        doc_id = int(path.rsplit("/", 1)[1])
        if method == "DELETE":
            self.deleted.append(path)
            return 200, json.dumps({"deleted": True})
        return 200, json.dumps(next(d for d in self.now if d["document_id"] == doc_id))


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(real_try.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(real_try.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))


def test_it_waits_until_the_file_is_filed_and_read():
    unfiled = _doc(None, status="indexing")
    api = _Lumogis([], [unfiled], [_doc(3, status="indexing")], [_doc(3)])
    assert api.remove_filed(NAME, TEXT) is True
    assert api.deleted == ["/api/v1/documents/3"]


def test_only_its_own_document_is_deleted():
    api = _Lumogis([_doc(1, text="my own letter"), _doc(2, name="other.txt"), _doc(3)])
    assert api.remove_filed(NAME, TEXT) is True
    assert api.deleted == ["/api/v1/documents/3"]


def test_the_same_name_with_another_text_is_kept_and_reported():
    api = _Lumogis([_doc(1, text="my own letter")])
    assert api.remove_filed(NAME, TEXT, wait=10) is False
    assert api.deleted == []


def test_it_does_not_start_while_the_member_sees_a_document(monkeypatch):
    api = _Lumogis([_doc(None, name="shared.pdf", status="indexing")])
    api.sign_in = lambda *a: None
    monkeypatch.setattr(real_try, "Lumogis", lambda base: api)
    monkeypatch.setattr(real_try, "ask", lambda *a: pytest.fail("a question was asked"))
    monkeypatch.setattr("sys.argv", ["cleaned_real_try.py", "--send"])
    monkeypatch.setenv("LUMOGIS_TRY_EMAIL", "kim@home.test")
    monkeypatch.setenv("LUMOGIS_TRY_PASSWORD", "x")
    with pytest.raises(SystemExit, match="can see documents"):
        real_try.main()


def test_a_leftover_stops_the_run(monkeypatch):
    api = _Lumogis([])
    api.sign_in = lambda *a: None
    asked: list[str] = []

    def ask(_api, case, *a):
        asked.append(case["id"])
        return {"id": case["id"], "problems": ["left"], "leftover": True, "seconds": 0}

    monkeypatch.setattr(real_try, "Lumogis", lambda base: api)
    monkeypatch.setattr(real_try, "ask", ask)
    monkeypatch.setattr("sys.argv", ["cleaned_real_try.py"])
    monkeypatch.setenv("LUMOGIS_TRY_EMAIL", "kim@home.test")
    monkeypatch.setenv("LUMOGIS_TRY_PASSWORD", "x")
    assert real_try.main() == 1
    assert len(asked) == 1


@pytest.mark.parametrize("gone", [True, False])
def test_a_sent_file_is_removed_and_a_leftover_is_reported(monkeypatch, gone):
    preview = {"id": "p", "digest": "d", "system": "s", "text": "t", "parts": [], "items": []}
    preview["hidden_items"] = 0
    api = _Lumogis([])
    removed: list[tuple[str, str]] = []
    api.remove_filed = lambda name, text: removed.append((name, text)) or gone
    ready = {"state": "ready", "left_out": [], "preview": preview}
    turns = {"messages": [{"message_id": "m"}]}

    def call(method, path, body=None, **kw):
        if path == "/api/v1/chat/cleaned":
            return 200, json.dumps(ready)
        if path.endswith("/send"):
            return 200, 'data: {"choices": [{"delta": {"content": "ok"}}]}'
        if path.startswith("/api/v1/chat/cleaned/sent/"):
            return 200, json.dumps(preview)
        return 200, json.dumps(turns)

    api.call = call
    case = {"id": "c", "question": "q", "private": [], "back": []}
    case["file"] = {"name": NAME, "text": TEXT}
    row = real_try._ask(api, case, "auto", True, ["a"], "chat")
    assert removed == [(NAME, TEXT)]
    assert row.get("leftover", False) is not gone
    assert bool(row["problems"]) is not gone
