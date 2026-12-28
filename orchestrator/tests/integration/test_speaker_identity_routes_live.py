# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/speaker-identity`` and ``/api/v1/admin/speaker-identity`` on real Postgres
(LUM-1111): who may call what, every status, and what an admin can never learn."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from routes.api_v1 import speaker_identity as routes
from services.house import registry as registry_mod
from services.speaker import identity_settings as ids
from tests._speaker_identity_house import ANNA
from tests._speaker_identity_house import BEN
from tests._speaker_identity_house import ENROLLED_AT
from tests._speaker_identity_house import SAT
from tests.integration.test_speaker_identity_live import _pg  # noqa: F401 - fixture
from tests.integration.test_speaker_identity_live import home  # noqa: F401 - fixture
from tests.integration.test_speaker_identity_live import ms  # noqa: F401 - fixture
from tests.integration.test_speaker_identity_live import world  # noqa: F401 - fixture
from tests.test_credential_tiers_routes import _mint_jwt
from tests.test_credential_tiers_routes import auth_env  # noqa: F401 - fixture

ME = "/api/v1/me/speaker-identity"
ADMIN = "/api/v1/admin/speaker-identity"
LINK = {
    "ha_person_entity": ANNA["person"],
    "presence_entity": ANNA["phone"],
    "voiceprint_entity": ANNA["voiceprint"],
}


@pytest.fixture
def api(home, auth_env):  # noqa: F811
    """``api(who, method, path, body)`` with Anna (admin), Ben (member) or nobody signed in."""
    import main

    routes._options_limiter._store.clear()
    home.w.fake.states = home.room.states()
    app = TestClient(main.app)  # no lifespan: the routes need the store only
    tokens = {"anna": _mint_jwt(home.anna, "admin"), "ben": _mint_jwt(home.ben, "user")}

    def call(who, method, path, body=None):
        headers = {"Authorization": f"Bearer {tokens[who]}"} if who else {}
        return app.request(method, path, json=body, headers=headers)

    return call


MEMBER_ROUTES = [
    ("GET", ME), ("PUT", ME), ("POST", f"{ME}/trial/restart"), ("POST", f"{ME}/go-live"),
    ("POST", f"{ME}/test-window"), ("GET", f"{ME}/log"), ("POST", f"{ME}/log/1/review"),
]  # fmt: skip
ADMIN_ROUTES = [
    ("GET", ADMIN), ("PUT", ADMIN), ("GET", f"{ADMIN}/options"),
    ("PUT", f"{ADMIN}/members/x"), ("PUT", f"{ADMIN}/speakers/{SAT}"),
]  # fmt: skip


@pytest.mark.parametrize(("method", "path"), MEMBER_ROUTES + ADMIN_ROUTES)
def test_nobody_gets_in_without_signing_in(api, method, path):
    assert api(None, method, path, {}).status_code == 401


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_a_member_cannot_use_the_admin_routes(api, method, path):
    assert api("ben", method, path, {}).status_code == 403


def test_a_speaker_token_opens_none_of_it(api, home):  # noqa: F811
    import main
    from services.speaker import tokens

    _token, plain = tokens.mint("probe", actor_user_id=home.anna)
    app = TestClient(main.app)
    for method, path in MEMBER_ROUTES + ADMIN_ROUTES:
        r = app.request(method, path, json={}, headers={"Authorization": f"Bearer {plain}"})
        assert r.status_code == 401, path


def test_every_writing_route_checks_the_origin():
    from csrf import require_same_origin

    for router in (routes.router, routes.admin_router):
        for r in router.routes:
            if r.methods != {"GET"}:
                assert require_same_origin in [d.dependency for d in r.dependencies], r.path


def test_link_confirm_turn_on(api, home):  # noqa: F811
    assert api("ben", "GET", ME).json()["linked"] is False
    r = api("ben", "PUT", ME, {"enabled": True})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "not_linked")
    r = api("ben", "PUT", ME, {"enabled": False, "confirm_voiceprint": True})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "not_linked")

    assert api("anna", "PUT", f"{ADMIN}/members/{home.ben}", LINK).status_code == 200
    r = api("ben", "GET", ME).json()
    assert (r["person_name"], r["phone_name"], r["voiceprint_name"]) == (
        "Anna", "Anna's phone", "Anna",
    )  # fmt: skip
    assert r["enabled"] is False
    r = api("ben", "PUT", ME, {"enabled": True})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "not_confirmed")
    r = api("ben", "PUT", ME, {"enabled": True, "confirm_voiceprint": True})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "no_speaker_report")
    ids.record_report({ANNA["voiceprint"]: ENROLLED_AT}, False, ha_time=home.room.now)
    r = api("ben", "PUT", ME, {"enabled": True, "confirm_voiceprint": True})
    assert r.status_code == 200 and r.json()["enabled"] and r.json()["trial_started_at"]
    assert r.json()["blockers"] == [
        "trial_days", "reviewed_rows", "test_O2", "test_O3", "test_O5", "test_O6",
    ]  # fmt: skip


def test_a_tick_for_o2_does_not_ride_along_with_a_changed_voiceprint(api, home):  # noqa: F811
    home.link()
    ids.record_report({ANNA["voiceprint"]: home.room.now}, False, ha_time=home.room.now)
    assert api("anna", "GET", ME).json()["voiceprint_changed"] is True
    body = {"enabled": True, "confirm_voiceprint": True, "owner_tests": {"O2": True, "O3": True}}
    r = api("anna", "PUT", ME, body).json()
    assert r["owner_tests"]["O2"] is False and r["owner_tests"]["O3"] is True
    assert r["live_since"] is None and r["voiceprint_changed"] is False


def test_go_live_and_windows_say_what_is_missing(api, home):  # noqa: F811
    home.link(live=False)
    r = api("anna", "POST", f"{ME}/go-live")
    assert r.status_code == 409 and "trial_days" in r.json()["detail"]["blockers"]
    r = api("anna", "POST", f"{ME}/test-window", {"kind": "live"})
    assert r.status_code == 409 and "test_O2" in r.json()["detail"]["blockers"]
    r = api("anna", "POST", f"{ME}/test-window", {"kind": "recording"})
    assert r.status_code == 200 and r.json()["test_window"] == "recording"
    assert api("anna", "POST", f"{ME}/test-window", {"kind": "party"}).status_code == 422
    assert api("ben", "POST", f"{ME}/test-window", {"kind": "recording"}).status_code == 409
    assert api("anna", "POST", f"{ME}/trial/restart").json()["test_window"] is None


def test_the_log_is_the_members_alone(api, home):  # noqa: F811
    home.link()
    home.ask_private()
    (row,) = api("anna", "GET", f"{ME}/log").json()
    assert (row["speaker"], row["reason"], row["live"]) == ("kitchen", "identified", True)
    assert api("ben", "GET", f"{ME}/log").json() == []
    path = f"{ME}/log/{row['id']}/review"
    assert api("ben", "POST", path, {"verdict": "me"}).status_code == 404
    assert (
        api("anna", "POST", f"{ME}/log/999999999999/review", {"verdict": "me"}).status_code == 404
    )
    assert api("anna", "POST", f"{ME}/log/{2**70}/review", {"verdict": "me"}).status_code == 404
    r = api("anna", "POST", path, {"verdict": "test"})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "not_a_test_row")
    assert api("anna", "POST", path, {"verdict": "maybe"}).status_code == 422
    assert api("anna", "POST", path, {"verdict": "me"}).json()["review"] == "me"
    assert api("anna", "GET", f"{ME}/log?limit=101").status_code == 422
    assert api("anna", "GET", f"{ME}/log?before={row['id']}").json() == []


def test_an_admin_never_learns_who_turned_it_on_or_whose_trial_failed(api, home):  # noqa: F811
    home.link(home.ben, BEN)
    before = api("anna", "GET", ADMIN).json()
    ids.put_member(home.ben, enabled=False, notify=False, owner_tests={})
    assert api("anna", "GET", ADMIN).json() == before
    ids.put_member(home.ben, enabled=True, notify=False, owner_tests={})
    ids.wrong_person(home.ben, live=True)
    after = api("anna", "GET", ADMIN).json()
    assert after["blockers"] == ["wrong_person"]
    assert home.ben not in str({k: v for k, v in after.items() if k != "links"})
    assert set(after["links"][0]) == {
        "user_id", "name", "ha_person_entity", "presence_entity", "voiceprint_entity",
    }  # fmt: skip


def test_the_admin_routes_statuses(api, home, monkeypatch):  # noqa: F811
    r = api("anna", "GET", f"{ADMIN}/options").json()
    assert [p["name"] for p in r["persons"]] == ["Anna", "Ben"]
    assert [p["entity_id"] for p in r["phones"]] == [ANNA["phone"], BEN["phone"]]
    assert [p["name"] for p in r["voiceprints"]] == ["Anna", "Ben"]

    assert api("anna", "PUT", f"{ADMIN}/members/nobody", LINK).status_code == 404
    half = {**LINK, "presence_entity": None}
    assert api("anna", "PUT", f"{ADMIN}/members/{home.anna}", half).status_code == 422
    bad = {**LINK, "ha_person_entity": "person.a/../../config"}
    assert api("anna", "PUT", f"{ADMIN}/members/{home.anna}", bad).status_code == 422
    assert api("anna", "PUT", f"{ADMIN}/members/{home.anna}", LINK).status_code == 200
    r = api("anna", "PUT", f"{ADMIN}/members/{home.ben}", LINK)
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "person_taken")

    sat = f"{ADMIN}/speakers/{SAT}"
    r = api("anna", "PUT", sat, {"personal_answers": False, "tested": False})
    assert r.json()["speakers"][0]["tested_at"] is None
    r = api("anna", "PUT", sat, {"personal_answers": True, "tested": True})
    assert r.json()["speakers"][0]["tested_at"] is not None
    other = f"{ADMIN}/speakers/assist_satellite.none"
    assert api("anna", "PUT", other, {"personal_answers": True, "tested": True}).status_code == 404

    home.ms.execute("UPDATE speaker_identity_household SET last_tts_disk_cache = NULL")
    api("anna", "PUT", ADMIN, {"voice_source": "voxprint", "trial_mode": True})
    r = api("anna", "PUT", ADMIN, {"voice_source": "voxprint", "trial_mode": False})
    assert r.status_code == 409 and r.json()["detail"]["blockers"] == ["speech_files_kept"]
    assert (
        api("anna", "PUT", ADMIN, {"voice_source": "alexa", "trial_mode": True}).status_code == 422
    )

    monkeypatch.setattr(registry_mod, "load_identity", lambda conn, *, deadline=None: None)
    assert api("anna", "GET", f"{ADMIN}/options").status_code == 503
    assert api("anna", "PUT", sat, {"personal_answers": True, "tested": True}).status_code == 503
    for _ in range(10):
        last = api("anna", "GET", f"{ADMIN}/options")
    assert last.status_code == 429


def test_a_failed_trial_that_is_off_or_belongs_to_a_disabled_account_stops_counting(api, home):  # noqa: F811
    home.link(home.ben, BEN)
    ids.wrong_person(home.ben, live=True)
    assert ids.house_blockers() == ["wrong_person"]
    home.ms.execute("UPDATE users SET disabled = TRUE WHERE id = %s", (home.ben,))
    assert ids.house_blockers() == []
    home.ms.execute("UPDATE users SET disabled = FALSE WHERE id = %s", (home.ben,))
    ids.put_member(home.ben, enabled=False, notify=False, owner_tests={})
    assert ids.house_blockers() == []


def test_personal_answers_never_renews_the_tested_mark(api, home, monkeypatch):  # noqa: F811
    """The voice sensor changed since the tests, or Home Assistant is down: the switch still
    works, and the mark stays with the old sensor."""
    from services.speaker import settings as speaker_settings

    home.ms.execute("UPDATE house_speakers SET tested_voice_entity = 'sensor.old'")
    before = speaker_settings.get_speaker(SAT)
    sat = f"{ADMIN}/speakers/{SAT}"
    monkeypatch.setattr(registry_mod, "load_identity", lambda conn, *, deadline=None: None)
    for on in (False, True):
        assert api("anna", "PUT", sat, {"personal_answers": on}).status_code == 200
        now = speaker_settings.get_speaker(SAT)
        assert now.personal_answers is on
        assert (now.tested_at, now.tested_voice_entity) == (before.tested_at, "sensor.old")


def test_a_stopped_voice_add_on_is_not_a_changed_voiceprint(api, home, monkeypatch):  # noqa: F811
    home.link()
    ids.record_report({ANNA["voiceprint"]: ENROLLED_AT}, False, ha_time=home.room.now)
    assert api("anna", "GET", ME).json()["voiceprint_changed"] is False
    monkeypatch.setattr(routes.link_options, "voiceprint_count", lambda e: None)
    assert api("anna", "GET", ME).json()["voiceprint_changed"] is False


@pytest.mark.parametrize(
    ("change", "blocker"),
    [
        ("UPDATE speaker_identity_household SET trial_mode = TRUE", "house_trial"),
        ("UPDATE house_speakers SET tested_at = NULL", "no_tested_speaker"),
        ("UPDATE speaker_identity_household SET last_tts_disk_cache = TRUE", "speech_files_kept"),
    ],
)
def test_the_spoken_test_needs_a_speaker_that_could_speak(api, home, change, blocker):  # noqa: F811
    home.link(live=False)
    assert blocker not in api("anna", "GET", ME).json()["spoken_test_blockers"]
    home.ms.execute(change)
    assert blocker in api("anna", "GET", ME).json()["spoken_test_blockers"]
    r = api("anna", "POST", f"{ME}/test-window", {"kind": "live"})
    assert r.status_code == 409 and blocker in r.json()["detail"]["blockers"]


def test_the_member_page_loads_while_home_assistant_is_down(api, home):  # noqa: F811
    home.link()
    home.w.fake.fail = {"/api/": 500}
    r = api("anna", "GET", ME)
    assert r.status_code == 200 and r.json()["linked"] is True
    r = api("anna", "PUT", ME, {"enabled": True, "confirm_voiceprint": True})
    ids.record_report({ANNA["voiceprint"]: ENROLLED_AT}, False, ha_time=home.room.now)
    r = api("anna", "PUT", ME, {"enabled": True, "confirm_voiceprint": True})
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "home_assistant_unreachable")
