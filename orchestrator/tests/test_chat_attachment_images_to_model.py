# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — photos reach a model only when it can see, within the image budget.

Real Postgres, real uploads, real image re-encoding (``image_prepare``); the provider is a
recording fake at the ``LLMProvider`` port, so each test reads exactly what the model was sent.
"""

from __future__ import annotations

import base64
import io
import logging

import pytest
from PIL import Image
from tests._chat_attachments_db import scratch_attachments_db
from tests._chat_turn_attachments import context_message
from tests._chat_turn_attachments import first_lumogis
from tests._chat_turn_attachments import image_bytes
from tests._chat_turn_attachments import make_turn_env
from tests._chat_turn_attachments import new_chat

from services import chat_attachments as svc
from services import image_prepare


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    return make_turn_env(monkeypatch, tmp_path, store, words=["Warranty", "2028"])


def _photo(env, name="p.jpg", size=(3000, 2000), exif=True, user="alice") -> str:
    return env.upload(user, name, image_bytes("JPEG", size=size, exif=exif), "image/jpeg")


def _images_of(call: dict) -> list:
    return call["messages"][-1].get("images") or []


def _decoded(part) -> Image.Image:
    mime = part["mime_type"] if isinstance(part, dict) else part.mime_type
    data = part["data_b64"] if isinstance(part, dict) else part.data_b64
    img = Image.open(io.BytesIO(base64.b64decode(data)))
    assert mime == "image/jpeg"
    return img


def test_turn_when_vision_model_then_one_resized_metadata_free_image_and_ocr_text(env):
    att = _photo(env)
    r = env.turn("alice", chat=new_chat(), attachment_ids=[att], model="cloud-vision")
    assert r.status_code == 200
    images = _images_of(env.last_call())
    assert len(images) == 1
    img = _decoded(images[0])
    assert max(img.size) <= 1568 and not img.getexif()
    assert "Warranty 2028" in str(context_message(env.last_call())["content"])  # OCR text too
    assert first_lumogis(r)["attachments"] == [
        {"attachment_id": att, "image_sent": True, "text": "whole"}
    ]
    assert "You can also see the attached photos" in env.last_call()["system"]


def test_turn_when_ollama_vision_model_then_long_edge_at_most_1024(env):
    att = _photo(env)
    r = env.turn("alice", chat=new_chat(), attachment_ids=[att], model="local-vision-default")
    assert r.status_code == 200
    images = _images_of(env.last_call())
    assert len(images) == 1 and max(_decoded(images[0]).size) <= 1024


def test_turn_when_six_photos_across_two_turns_then_at_most_four_current_first(env):
    chat = new_chat()
    first = [_photo(env, f"a{i}.jpg", (80, 60)) for i in range(3)]
    r1 = env.turn("alice", chat=chat, attachment_ids=first, model="cloud-vision")
    assert r1.status_code == 200
    last = str(env.messages_rows(chat)[-1]["message_id"])
    second = [_photo(env, f"b{i}.jpg", (90, 70)) for i in range(3)]
    r2 = env.turn(
        "alice", chat=chat, attachment_ids=second, model="cloud-vision", after=last, text="and now?"
    )
    assert r2.status_code == 200
    sent = _images_of(env.last_call())
    assert len(sent) == 4
    assert {i["attachment_id"] for i in first_lumogis(r2)["attachments"] if i["image_sent"]} == set(
        second
    )  # the current turn's three came first
    assert all(i["image_sent"] for i in first_lumogis(r2)["attachments"])


@pytest.mark.parametrize("model,budget", [("local-vision", 4096), ("local-vision-default", 6144)])
def test_turn_when_ollama_budget_is_small_then_only_the_first_photo_is_sent(env, model, budget):
    atts = [_photo(env, f"c{i}.jpg", (80, 60)) for i in range(3)]
    r = env.turn("alice", chat=new_chat(), attachment_ids=atts, model=model)
    assert r.status_code == 200
    assert len(_images_of(env.last_call())) == 1  # 2 x 1300 > 0.30 x budget
    sent = [i["image_sent"] for i in first_lumogis(r)["attachments"]]
    assert sent == [True, False, False]
    del budget


def test_turn_when_photos_sent_then_text_share_is_reduced_by_the_image_tokens(env, monkeypatch):
    from routes import chat as chat_route

    shares: list[int] = []
    real = chat_route._build_attachment_group

    def spy(*a, **kw):
        shares.append(kw["text_share"])
        return real(*a, **kw)

    monkeypatch.setattr(chat_route, "_build_attachment_group", spy)
    att = _photo(env)
    r = env.turn("alice", chat=new_chat(), attachment_ids=[att], model="local-vision")
    assert r.status_code == 200
    assert shares == [int(0.43 * 4096) - 1300]


def test_turn_when_photos_sent_then_no_log_record_holds_base64(env, caplog):
    att = _photo(env)
    with caplog.at_level(logging.DEBUG):
        r = env.turn("alice", chat=new_chat(), attachment_ids=[att], model="cloud-vision")
    assert r.status_code == 200 and len(_images_of(env.last_call())) == 1
    assert not [rec for rec in caplog.records if "base64," in rec.getMessage()]


def test_turn_when_blind_model_then_no_images_reach_the_provider(env):
    att = _photo(env)
    r = env.turn("alice", chat=new_chat(), attachment_ids=[att], model="cloud-blind")
    assert r.status_code == 200
    assert _images_of(env.last_call()) == []
    assert first_lumogis(r)["attachments"][0]["image_sent"] is False
    assert "You can also see the attached photos" not in env.last_call()["system"]
    assert "Warranty 2028" in str(context_message(env.last_call())["content"])


def test_turn_when_privacy_falls_back_to_a_blind_model_then_no_image_bytes_are_sent(
    env, monkeypatch
):
    import services.privacy_mode as privacy_mode

    meta = {"requested_model": "cloud-vision", "effective_model": "blind"}
    monkeypatch.setattr(
        privacy_mode,
        "resolve_model_for_request",
        lambda model, user_id: ("blind", meta) if model == "cloud-vision" else (model, None),
    )
    att = _photo(env)
    r = env.turn("alice", chat=new_chat(), attachment_ids=[att], model="cloud-vision")
    assert r.status_code == 200
    assert _images_of(env.last_call()) == []
    assert first_lumogis(r)["privacy"] == meta
    assert first_lumogis(r)["attachments"][0]["image_sent"] is False


def test_turn_when_one_model_copy_fails_then_it_is_skipped_and_the_others_are_sent(
    env, monkeypatch, caplog
):
    atts = [_photo(env, f"d{i}.jpg", (80, 60)) for i in range(3)]
    real = image_prepare.model_copy
    bad = env.attachment_row(atts[0])["stored_path"]

    def flaky(path, *, long_edge):
        if str(path) == bad:
            raise OSError("file vanished")  # what Pillow raises for a missing file
        return real(path, long_edge=long_edge)

    monkeypatch.setattr(image_prepare, "model_copy", flaky)
    with caplog.at_level(logging.WARNING):
        r = env.turn("alice", chat=new_chat(), attachment_ids=atts, model="cloud-vision")
    assert r.status_code == 200
    assert len(_images_of(env.last_call())) == 2
    assert [i["image_sent"] for i in first_lumogis(r)["attachments"]] == [False, True, True]
    assert any("chat_attachment_model_copy_failed" in rec.getMessage() for rec in caplog.records)


def test_turn_when_photo_seen_before_then_the_model_copy_is_reused_from_the_cache(env, monkeypatch):
    calls = {"n": 0}
    real = image_prepare.model_copy

    def counting(path, *, long_edge):
        calls["n"] += 1
        return real(path, long_edge=long_edge)

    monkeypatch.setattr(image_prepare, "model_copy", counting)
    svc._MODEL_COPIES.clear()
    chat = new_chat()
    att = _photo(env)
    assert (
        env.turn("alice", chat=chat, attachment_ids=[att], model="cloud-vision").status_code == 200
    )
    last = str(env.messages_rows(chat)[-1]["message_id"])
    r = env.turn("alice", chat=chat, after=last, text="and?", model="cloud-vision")
    assert r.status_code == 200 and len(_images_of(env.last_call())) == 1
    assert calls["n"] == 1
