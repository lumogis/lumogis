# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The speaker routes for admins and members, through the real app on real Postgres (LUM-907).

Who may see and do what: the admin's tokens, settings and speakers; the approvals a speaker asked
an admin for (LUM-1120: admins only, the role checked on every call). Skips without a backend on a
laptop; fails under ``scripts/test-env.sh run --tier 2``.
"""

from __future__ import annotations

import json
import os
import uuid

import pytest
from fastapi.testclient import TestClient
from services.speaker import SPEAKER_USER_ID
from services.speaker import tokens as speaker_tokens
from tests.integration._pgguard import require_postgres

import config


@pytest.fixture(scope="module")
def _pg():
    try:
        from adapters.postgres_store import PostgresStore

        store = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not store.ping():
            raise RuntimeError("postgres ping failed")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
    return store


@pytest.fixture
def app(_pg, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-speaker-routes-secret-do-not-use")
    monkeypatch.setattr(config, "get_metadata_store", lambda: _pg)
    tag = uuid.uuid4().hex[:8]
    ids = {"admin": f"adm-{tag}", "anna": f"anna-{tag}", "ben": f"ben-{tag}"}
    for key, role in (("admin", "admin"), ("anna", "user"), ("ben", "user")):
        _pg.execute(
            "INSERT INTO users "
            "(id, email, password_hash, role, disabled, allows_shared, display_name) "
            "VALUES (%s, %s, 'x', %s, FALSE, TRUE, %s)",
            (ids[key], f"{ids[key]}@home.lan", role, key.title()),
        )
    # Admins other modules left in a shared database would be candidates and would hide the
    # "only the admins I made" assertions: park them for this test, restore them in teardown.
    others = [
        r["id"]
        for r in _pg.fetch_all(
            "SELECT id FROM users WHERE disabled = FALSE AND id <> ALL(%s)", (list(ids.values()),)
        )
    ]
    if others:
        _pg.execute("UPDATE users SET disabled = TRUE WHERE id = ANY(%s)", (others,))
    extra: list[str] = []

    def add_user(role: str, name: str) -> str:
        uid = f"{name.lower()}-{tag}"
        _pg.execute(
            "INSERT INTO users "
            "(id, email, password_hash, role, disabled, allows_shared, display_name) "
            "VALUES (%s, %s, 'x', %s, FALSE, TRUE, %s)",
            (uid, f"{uid}@home.lan", role, name),
        )
        extra.append(uid)
        return uid

    for table in ("speaker_tokens", "house_speakers", "speaker_requests", "speaker_conversations"):
        _pg.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed names
    _pg.execute("DELETE FROM connector_permissions WHERE user_id = %s", (SPEAKER_USER_ID,))
    _pg.execute("DELETE FROM app_settings WHERE key = 'house.off_limits_entities'")
    import main
    from auth import mint_access_token

    client = TestClient(main.app)

    def as_(who: str, role: str | None = None) -> dict:
        """A bearer for a key of ``ids`` (or a user id from ``add_user``); the role is the claim."""
        role = role or ("admin" if who == "admin" else "user")
        return {"Authorization": f"Bearer {mint_access_token(ids.get(who, who), role)}"}

    yield type("App", (), {"c": client, "ids": ids, "as_": as_, "ms": _pg, "add_user": add_user})
    for uid in (*ids.values(), *extra):
        _pg.execute("DELETE FROM users WHERE id = %s", (uid,))
    if others:
        _pg.execute("UPDATE users SET disabled = FALSE WHERE id = ANY(%s)", (others,))
    for table in ("speaker_tokens", "house_speakers", "speaker_requests", "speaker_conversations"):
        _pg.execute(f"DELETE FROM {table}")  # noqa: S608
    _pg.execute("DELETE FROM connector_permissions WHERE user_id = %s", (SPEAKER_USER_ID,))
    _pg.execute("DELETE FROM app_settings WHERE key = 'house.off_limits_entities'")


BASE = "/api/v1/admin/house"


def test_a_member_cannot_reach_any_admin_speaker_route(app):
    for method, path in (
        ("GET", f"{BASE}/speaker-tokens"),
        ("POST", f"{BASE}/speaker-tokens"),
        ("GET", f"{BASE}/speaker-settings"),
        ("PUT", f"{BASE}/speaker-settings"),
        ("GET", f"{BASE}/speakers"),
    ):
        r = app.c.request(method, path, headers=app.as_("anna"), json={})
        assert r.status_code == 403, (path, r.status_code)


def test_the_admin_mints_lists_and_revokes_and_the_token_is_shown_once(app):
    r = app.c.post(f"{BASE}/speaker-tokens", headers=app.as_("admin"), json={"label": "Kitchen"})
    assert r.status_code == 201 and r.json()["token"].startswith("lspk_")
    token_id = r.json()["id"]
    listing = app.c.get(f"{BASE}/speaker-tokens", headers=app.as_("admin")).json()
    assert [t["id"] for t in listing] == [token_id] and "token" not in listing[0]
    assert (
        app.c.delete(f"{BASE}/speaker-tokens/{token_id}", headers=app.as_("admin")).status_code
        == 204
    )
    assert (
        app.c.delete(f"{BASE}/speaker-tokens/{token_id}", headers=app.as_("admin")).status_code
        == 404
    )
    assert app.c.get(f"{BASE}/speaker-tokens", headers=app.as_("admin")).json() == []


def test_minting_refuses_a_bad_label_too_many_tokens_and_sign_in_off(app, monkeypatch):
    admin = app.as_("admin")
    assert (
        app.c.post(f"{BASE}/speaker-tokens", headers=admin, json={"label": ""}).status_code == 422
    )
    for i in range(5):
        assert (
            app.c.post(f"{BASE}/speaker-tokens", headers=admin, json={"label": f"t{i}"}).status_code
            == 201
        )
    over = app.c.post(f"{BASE}/speaker-tokens", headers=admin, json={"label": "one more"})
    assert over.status_code == 409 and over.json() == {"error": "too_many_tokens"}
    monkeypatch.setenv("AUTH_ENABLED", "false")
    off = app.c.post(f"{BASE}/speaker-tokens", json={"label": "x"})
    assert off.status_code == 409 and off.json() == {"error": "sign_in_required"}


def test_the_token_a_route_minted_opens_the_speaker_check(app, monkeypatch):
    plain = app.c.post(
        f"{BASE}/speaker-tokens", headers=app.as_("admin"), json={"label": "Kitchen"}
    ).json()["token"]
    import routes.api_v1.house_conversation as hc

    monkeypatch.setattr(hc, "house_available", lambda: False)
    r = app.c.get("/api/v1/house/speaker/check", headers={"Authorization": f"Bearer {plain}"})
    assert r.status_code == 200 and r.json() == {"ok": True, "house": False, "contract": 1}


def test_settings_default_to_do_after_the_first_token_and_round_trip(app):
    admin = app.as_("admin")
    app.c.post(f"{BASE}/speaker-tokens", headers=admin, json={"label": "Kitchen"})
    got = app.c.get(f"{BASE}/speaker-settings", headers=admin).json()
    assert got["operate_mode"] == "DO" and got["off_limits_entities"] == []
    assert "every lock" in got["always_off_limits"]
    put = app.c.put(
        f"{BASE}/speaker-settings",
        headers=admin,
        json={"operate_mode": "ASK", "off_limits_entities": ["Switch.Freezer"]},
    )
    assert put.status_code == 200
    assert put.json()["operate_mode"] == "ASK" and put.json()["off_limits_entities"] == [
        "switch.freezer"
    ]
    bad = app.c.put(
        f"{BASE}/speaker-settings",
        headers=admin,
        json={"operate_mode": "DO", "off_limits_entities": ["not an id"]},
    )
    assert bad.status_code == 422
    assert app.c.get(f"{BASE}/speaker-settings", headers=admin).json()["operate_mode"] == "ASK"


def test_speakers_are_listed_and_renamed(app):
    from services.speaker import settings

    settings.touch_speaker(
        "assist_satellite.kitchen", "kitchen", known_ids=frozenset({"assist_satellite.kitchen"})
    )
    admin = app.as_("admin")
    one = app.c.get(f"{BASE}/speakers", headers=admin).json()
    assert [s["satellite_id"] for s in one] == ["assist_satellite.kitchen"]
    assert set(one[0]) == {"satellite_id", "area_id", "label", "last_seen"}
    url = f"{BASE}/speakers/assist_satellite.kitchen"
    ok = app.c.put(url, headers=admin, json={"label": "Kitchen"})
    assert ok.status_code == 200 and ok.json()["label"] == "Kitchen"
    missing = app.c.put(
        f"{BASE}/speakers/assist_satellite.nope", headers=admin, json={"label": "K"}
    )
    assert missing.status_code == 404
    assert app.c.put(url, headers=admin, json={"label": "x" * 41}).status_code == 422


def test_a_speaker_put_with_the_old_fields_is_renamed_and_returns_only_four_fields(app):
    # RT3: an old client that still sends member_ids / personal_read_aloud gets 200, not 422.
    from services.speaker import settings

    settings.touch_speaker(
        "assist_satellite.kitchen", "kitchen", known_ids=frozenset({"assist_satellite.kitchen"})
    )
    r = app.c.put(
        f"{BASE}/speakers/assist_satellite.kitchen",
        headers=app.as_("admin"),
        json={"label": "Kitchen", "member_ids": ["x"], "personal_read_aloud": True},
    )
    assert r.status_code == 200
    assert set(r.json()) == {"satellite_id", "area_id", "label", "last_seen"}
    assert r.json()["label"] == "Kitchen"


def test_the_house_page_says_what_speakers_need(app, monkeypatch):
    from services.speaker import turn

    monkeypatch.setattr(turn, "speaker_model", lambda: None)
    body = app.c.get(BASE, headers=app.as_("admin")).json()
    assert (
        body["speakers_model_tools"] is False and body["speakers_model_reason"] == "no_local_model"
    )
    assert body["speakers_need_sign_in"] is False


# -- approvals --------------------------------------------------------------------------------

REQUESTS = "/api/v1/speaker-requests"


def _request_for(app, *candidates):
    """An open action request that these users were asked to approve."""
    from services.house.off_limits import CallSpec
    from services.speaker.requests import _args_hash

    call = {"domain": "light", "service": "turn_on", "entity_ids": ["light.kitchen"], "data": {}}
    spec = CallSpec("light", "turn_on", ("light.kitchen",), {})
    row = app.ms.fetch_one(
        "INSERT INTO speaker_requests (kind, action, args_hash, action_words, utterance, reason, "
        "token_id, candidates, expires_at) VALUES ('action', %s::jsonb, %s, 'turn on the kitchen "
        "light', 'turn on the kitchen light', 'read_outside', %s::uuid, %s, "
        "now() + interval '1 day') RETURNING id",
        (
            json.dumps({"calls": [call], "names": {}, "left_out": [], "action": "turn_on"}),
            _args_hash([spec]),
            str(uuid.uuid4()),
            list(candidates),
        ),
    )
    return str(row["id"])


@pytest.fixture
def house_ok(monkeypatch):
    """An approval that gets past the house: the recheck and the post are stand-ins."""
    from services.house import connection
    from services.speaker import requests as req_mod

    posts: list[object] = []

    def run(checked, deadline=None):
        posts.extend(checked)
        return req_mod.ha_write.Ran(done=tuple(i for c in checked for i in c.entity_ids))

    monkeypatch.setattr(connection, "house_available", lambda: True)
    monkeypatch.setattr(
        req_mod.ha_write,
        "recheck_all",
        lambda specs, **kw: req_mod.ha_write.Work(checked=specs),
    )
    monkeypatch.setattr(req_mod.ha_write, "run_calls", run)
    return posts


def test_an_action_request_is_visible_to_admins_and_404_to_members(app):
    # RT2: a candidate admin reads it; a member, even a named candidate, never does.
    rid = _request_for(app, app.ids["admin"])
    mine = app.c.get(f"{REQUESTS}/{rid}", headers=app.as_("admin"))
    assert mine.status_code == 200
    body = mine.json()
    assert body["kind"] == "action" and body["state"] == "open" and body["speaker_label"]
    assert body["action_words"] == "turn on the kitchen light" and "question" not in body
    for who in ("anna", "ben"):
        assert app.c.get(f"{REQUESTS}/{rid}", headers=app.as_(who)).status_code == 404
    named = _request_for(app, app.ids["anna"])  # a member named in the row is still not enough
    assert app.c.get(f"{REQUESTS}/{named}", headers=app.as_("anna")).status_code == 404
    unknown = f"{REQUESTS}/{uuid.uuid4()}"
    assert app.c.get(unknown, headers=app.as_("admin")).status_code == 404
    assert app.c.get(f"{REQUESTS}/not-a-uuid", headers=app.as_("admin")).status_code == 404


def test_the_hand_off_routes_are_gone(app):
    # RT1: claim, read-aloud and the member prefs are removed (404, or 405 where the path exists).
    rid = _request_for(app, app.ids["admin"])
    admin = app.as_("admin")
    for method, path in (
        ("POST", f"{REQUESTS}/{rid}/claim"),
        ("POST", f"{REQUESTS}/{rid}/read-aloud"),
        ("GET", "/api/v1/me/speaker-prefs"),
        ("PUT", "/api/v1/me/speaker-prefs"),
    ):
        got = app.c.request(method, path, headers=admin, json={})
        assert got.status_code in (404, 405), (method, path, got.status_code)


def test_decline_and_a_closed_request(app):
    rid = _request_for(app, app.ids["admin"])
    assert app.c.post(f"{REQUESTS}/{rid}/decline", headers=app.as_("admin")).status_code == 200
    again = app.c.post(f"{REQUESTS}/{rid}/approve", headers=app.as_("admin"))
    assert again.status_code == 409 and again.json() == {"error": "declined"}


def test_approve_is_refused_for_a_non_candidate(app, house_ok):
    rid = _request_for(app, app.ids["admin"])
    other_admin = app.add_user("admin", "Zed")
    for who, role in (("anna", None), ("ben", None), (other_admin, "admin")):
        r = app.c.post(f"{REQUESTS}/{rid}/approve", headers=app.as_(who, role))
        assert r.status_code == 404, who
    assert house_ok == []  # nothing was posted for any of them
    done = app.c.post(f"{REQUESTS}/{rid}/approve", headers=app.as_("admin"))
    assert done.status_code == 200 and done.json()["done"] is True and len(house_ok) == 1


def test_a_demoted_admin_gets_404_on_a_pending_request(app, house_ok):
    # RT4: the candidate list is a snapshot; the role is read again on every call.
    boss = app.add_user("admin", "Boss")
    rid = _request_for(app, app.ids["admin"], boss)
    assert app.c.get(f"{REQUESTS}/{rid}", headers=app.as_(boss, "admin")).status_code == 200
    demote = app.c.patch(
        f"/api/v1/admin/users/{boss}", headers=app.as_("admin"), json={"role": "user"}
    )
    assert demote.status_code == 200, demote.text
    # The demoted admin's old token still says admin: only the database role counts.
    stale = app.as_(boss, "admin")
    assert app.c.get(f"{REQUESTS}/{rid}", headers=stale).status_code == 404
    assert app.c.post(f"{REQUESTS}/{rid}/approve", headers=stale).status_code == 404
    assert app.c.post(f"{REQUESTS}/{rid}/decline", headers=stale).status_code == 404
    assert house_ok == []
    ok = app.c.post(f"{REQUESTS}/{rid}/approve", headers=app.as_("admin"))
    assert ok.status_code == 200 and len(house_ok) == 1


def test_a_signed_out_caller_is_401_everywhere(app):
    for method, path in (
        ("GET", f"{REQUESTS}/{uuid.uuid4()}"),
        ("POST", f"{REQUESTS}/{uuid.uuid4()}/approve"),
        ("POST", f"{REQUESTS}/{uuid.uuid4()}/decline"),
        ("GET", f"{BASE}/speaker-tokens"),
    ):
        assert app.c.request(method, path).status_code == 401


def _listed(app, who, role=None):
    got = app.c.get(REQUESTS, headers=app.as_(who, role))
    assert got.status_code == 200, got.text
    return [r["id"] for r in got.json()["requests"]]


def test_an_open_request_is_listed_for_its_candidates_with_nothing_but_id_and_end(app):
    rid = _request_for(app, app.ids["admin"], app.ids["anna"])
    got = app.c.get(REQUESTS, headers=app.as_("admin")).json()
    assert list(got) == ["requests"]
    assert [sorted(r) for r in got["requests"]] == [["expires_at", "id"]]
    assert got["requests"][0]["id"] == rid
    assert _listed(app, "anna") == []  # a member, even a named one
    later = app.add_user("admin", "Late")  # an admin who joined after the request
    assert _listed(app, later, "admin") == []


def test_the_oldest_open_request_is_listed_first(app):
    first = _request_for(app, app.ids["admin"])
    second = _request_for(app, app.ids["admin"])
    app.ms.execute(
        "UPDATE speaker_requests SET created_at = now() - interval '1 minute' WHERE id = %s::uuid",
        (second,),
    )
    assert _listed(app, "admin") == [second, first]


@pytest.mark.parametrize("answer", ["approve", "decline", "expire"])
def test_an_answered_or_expired_request_is_no_longer_listed(app, house_ok, answer):
    rid = _request_for(app, app.ids["admin"])
    assert _listed(app, "admin") == [rid]
    if answer == "expire":
        app.ms.execute(
            "UPDATE speaker_requests SET expires_at = now() - interval '1 second' "
            "WHERE id = %s::uuid",
            (rid,),
        )
    else:
        done = app.c.post(f"{REQUESTS}/{rid}/{answer}", headers=app.as_("admin"))
        assert done.status_code == 200, done.text
    assert _listed(app, "admin") == []


def test_the_list_needs_a_sign_in_and_a_speaker_token_does_not_open_it(app):
    _request_for(app, app.ids["admin"])
    assert app.c.get(REQUESTS).status_code == 401
    _token, plain = speaker_tokens.mint("Kitchen", actor_user_id=app.ids["admin"])
    got = app.c.get(REQUESTS, headers={"Authorization": f"Bearer {plain}"})
    assert got.status_code == 401


def test_deleting_an_admin_removes_them_from_pending_requests(app):
    from services import users

    other = app.add_user("admin", "Other")
    rid = _request_for(app, app.ids["admin"], other)
    assert users.delete_user(other) is not False
    assert app.ms.fetch_one("SELECT candidates FROM speaker_requests WHERE id = %s::uuid", (rid,))[
        "candidates"
    ] == [app.ids["admin"]]
