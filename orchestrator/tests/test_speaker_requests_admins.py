# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Speaker approvals go to enabled admins only; the role is rechecked on every tap (LUM-1120)."""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone
from types import SimpleNamespace

import httpx
import pytest
from services.house import connection
from services.house import ha_write
from services.house.ha_write import HAWriter
from services.house.off_limits import CallSpec
from services.speaker import requests as requests_mod

import config
from tests import _house_fakes as fakes

REQUEST_ID = str(uuid.uuid4())


def _user(uid, role="user", disabled=False):
    return SimpleNamespace(id=uid, role=role, disabled=disabled)


def test_q1_candidates_are_the_enabled_admins_only(monkeypatch):
    users = [
        _user("A", "admin"),
        _user("B", "admin", disabled=True),
        _user("C", "user"),
    ]
    monkeypatch.setattr(requests_mod.users_service, "list_users", lambda: users)
    assert requests_mod.candidates() == ["A"]


class _Store:
    """Records every write; the one read returns an open request that A can see."""

    def __init__(self):
        self.writes = []
        self.row = {
            "id": uuid.UUID(REQUEST_ID),
            "kind": "action",
            "state": "open",
            "candidates": ["A"],
            "past": False,
            "claimed_by": None,
            "action": None,
            "args_hash": "x",
            "action_words": "turn on the oven",
            "utterance": "turn on the oven",
            "reason": "read_outside",
            "satellite_id": None,
            "area_id": None,
            "created_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc),
        }

    def fetch_one(self, sql, params=()):
        if sql.lstrip().upper().startswith("SELECT"):
            return self.row
        self.writes.append(sql)
        return None

    def execute(self, sql, params=()):
        self.writes.append(sql)


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setattr(config, "get_metadata_store", lambda: s)
    return s


def test_q2_a_demoted_admin_can_no_longer_see_or_approve(store, monkeypatch):
    monkeypatch.setattr(
        requests_mod.users_service, "get_user_by_id", lambda uid: _user("A", "admin")
    )
    assert requests_mod.get_for_member(REQUEST_ID, "A") is not None  # still an admin
    monkeypatch.setattr(
        requests_mod.users_service, "get_user_by_id", lambda uid: _user("A", "user")
    )
    assert requests_mod.get_for_member(REQUEST_ID, "A") is None
    assert requests_mod.approve(REQUEST_ID, "A").status == 404
    assert requests_mod.decline(REQUEST_ID, "A").status == 404
    assert store.writes == []  # not one UPDATE ran


def test_q3_only_an_enabled_admin_gets_a_list_and_the_table_is_not_read_for_others(monkeypatch):
    def no_store():
        raise AssertionError("the table was read")

    monkeypatch.setattr(config, "get_metadata_store", no_store)
    for who in (_user("A", "user"), _user("A", "admin", disabled=True), None):
        monkeypatch.setattr(requests_mod.users_service, "get_user_by_id", lambda uid, w=who: w)
        assert requests_mod.open_for("A") == []


def test_q2b_a_disabled_or_missing_admin_gets_404(store, monkeypatch):
    for gone in (_user("A", "admin", disabled=True), None):
        monkeypatch.setattr(requests_mod.users_service, "get_user_by_id", lambda uid, g=gone: g)
        assert requests_mod.decline(REQUEST_ID, "A").status == 404
    assert store.writes == []


def test_long_action_words_count_devices_not_numbers():
    ids = [f"climate.a_rather_long_entity_id_number_{i}" for i in range(6)]
    words = "set the temperature of " + ", ".join(f"{i} to 21.5" for i in ids)
    cut = requests_mod._fit(words, len(ids))
    assert cut.endswith("_number_2 to 21.5 and 3 more")


def test_long_action_words_are_cut_at_a_device():
    ids = [f"light.a_rather_long_entity_id_number_{i}" for i in range(6)]
    words = "set the brightness of " + ", ".join(ids)
    cut = requests_mod._fit(words, len(ids))
    assert len(cut) <= requests_mod.MAX_ACTION_WORDS and cut.endswith("_number_2 and 3 more")
    assert requests_mod._fit("turn off light.a", 1) == "turn off light.a"


def _stored_request(store, monkeypatch):
    """An open request for two lamps, as ``create_action`` writes it, and the tap that runs it."""
    calls = [CallSpec("light", "turn_off", ("light.desk", "light.ceiling"), {})]
    store.row["action"] = {
        "calls": [requests_mod._as_stored(c) for c in calls],
        "names": {"light.desk": "Desk lamp"},
        "left_out": [],
        "action": "turn_off",
    }
    store.row["args_hash"] = requests_mod._args_hash(calls)
    monkeypatch.setattr(store, "fetch_one", lambda sql, params=(): store.row)
    monkeypatch.setattr(
        requests_mod.users_service, "get_user_by_id", lambda uid: _user("A", "admin")
    )
    monkeypatch.setattr(connection, "house_available", lambda: True)
    checked = requests_mod.ha_write.Work(checked=("checked",))
    monkeypatch.setattr(requests_mod.ha_write, "recheck_all", lambda c, **kw: checked)
    monkeypatch.setattr(requests_mod.permissions, "check_permission", lambda *a, **kw: True)
    monkeypatch.setattr(requests_mod.activity, "record_ran", lambda **kw: None)


def test_the_id_stays_behind_the_name(store, monkeypatch):
    _stored_request(store, monkeypatch)
    view = requests_mod.get_for_member(REQUEST_ID, "A")
    assert [d.name for d in view.devices] == ["Desk lamp (light.desk)", "light.ceiling"]


def test_a_stored_call_that_was_changed_is_not_run(store, monkeypatch):
    _stored_request(store, monkeypatch)
    store.row["action"]["calls"][0]["entity_ids"] = ["light.other"]
    monkeypatch.setattr(requests_mod.ha_write, "run_calls", lambda *a, **kw: pytest.fail("ran"))
    assert requests_mod.approve(REQUEST_ID, "A").body == {"error": "tampered"}


@pytest.mark.parametrize(
    "failed,unsure", [((), ()), (("light.ceiling",), ()), ((), ("light.ceiling",))]
)
def test_an_approval_that_did_only_part_says_so(store, monkeypatch, failed, unsure):
    _stored_request(store, monkeypatch)
    done = ("light.desk",) if failed or unsure else ("light.desk", "light.ceiling")
    ran = requests_mod.ha_write.Ran(done, failed, unsure)
    monkeypatch.setattr(requests_mod.ha_write, "run_calls", lambda *a, **kw: ran)
    got = requests_mod.approve(REQUEST_ID, "A")
    assert got.status == 200 and got.body.get("partial", False) is bool(failed or unsure)


# -- an approval after a lamp was switched off or went offline (C24, C27) ---------------------

LAMPS = ("light.desk", "light.ceiling")


def _asked(store, monkeypatch, action, calls, **states):
    """An open request holding *calls*, against a house where each lamp has its state by now."""
    store.row["action"] = {
        "calls": [requests_mod._as_stored(c) for c in calls],
        "names": {},
        "left_out": [],
        "action": action,
    }
    store.row["args_hash"] = requests_mod._args_hash(calls)
    monkeypatch.setattr(store, "fetch_one", lambda sql, params=(): store.row)
    monkeypatch.setattr(
        requests_mod.users_service, "get_user_by_id", lambda uid: _user("A", "admin")
    )
    fake = fakes.FakeHA(states=[fakes.state(i, states.get(i[6:], "on")) for i in LAMPS])
    fakes.connect(monkeypatch, ha=fake)
    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(fake))
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset())
    monkeypatch.setattr(requests_mod.permissions, "check_permission", lambda *a, **kw: True)
    recorded = []
    monkeypatch.setattr(requests_mod.activity, "record_ran", lambda **kw: recorded.append(kw))
    return fake, recorded


def _dimmed():
    return [
        CallSpec("light", "turn_on", (i,), {"brightness_pct": p}) for i, p in zip(LAMPS, (35, 55))
    ]


def _refused_and_failed(store, fake, recorded, reason, words):
    got = requests_mod.approve(REQUEST_ID, "A")
    assert got.status == 409
    assert got.body == {"error": reason, "words": words}
    assert fake.posts == [] and recorded == []
    assert len(store.writes) == 1 and "state = 'failed'" in store.writes[0]


def test_a_step_on_a_lamp_switched_off_since_sends_nothing(store, monkeypatch):
    fake, recorded = _asked(store, monkeypatch, "dimmer", _dimmed(), desk="off", ceiling="off")
    _refused_and_failed(store, fake, recorded, "is_off", "That's off already.")


@pytest.mark.parametrize(
    "action, service, data",
    [("turn_off", "turn_off", {}), ("set_brightness", "turn_on", {"brightness_pct": 20})],
)
def test_a_lamp_offline_by_now_is_not_sent_to(store, monkeypatch, action, service, data):
    calls = [CallSpec("light", service, ("light.desk",), data)]
    fake, recorded = _asked(store, monkeypatch, action, calls, desk="unavailable")
    _refused_and_failed(store, fake, recorded, "offline", "That device is offline.")


def test_a_step_with_one_lamp_off_and_one_offline_says_offline(store, monkeypatch):
    fake, recorded = _asked(
        store, monkeypatch, "dimmer", _dimmed(), desk="off", ceiling="unavailable"
    )
    _refused_and_failed(store, fake, recorded, "offline", "That device is offline.")


def test_a_value_the_person_said_is_posted_to_a_lamp_that_is_off(store, monkeypatch):
    calls = [CallSpec("light", "turn_on", ("light.desk",), {"brightness_pct": 20})]
    fake, _ = _asked(store, monkeypatch, "set_brightness", calls, desk="off")
    got = requests_mod.approve(REQUEST_ID, "A")
    assert got.status == 200 and "partial" not in got.body
    assert fake.calls == [("light", "turn_on", {"entity_id": ["light.desk"], "brightness_pct": 20})]


@pytest.mark.parametrize("state, said", [("off", "off already"), ("unavailable", "offline")])
def test_a_step_does_the_lamp_still_on_and_names_the_other(store, monkeypatch, state, said):
    fake, recorded = _asked(store, monkeypatch, "dimmer", _dimmed(), desk=state)
    got = requests_mod.approve(REQUEST_ID, "A")
    assert fake.calls == [
        ("light", "turn_on", {"entity_id": ["light.ceiling"], "brightness_pct": 55})
    ]
    assert got.status == 200 and got.body["partial"] is True
    assert got.body["words"] == (
        f"Done: set the brightness of light.ceiling to 55 percent. light.desk is {said}."
    )
    assert recorded[0]["left_out"] == ("light.desk",) and recorded[0]["done"] == ("light.ceiling",)
