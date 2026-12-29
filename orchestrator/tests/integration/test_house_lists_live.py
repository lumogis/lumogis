# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Shared lists against the test house: real Home Assistant, two ``local_todo`` lists (LUM-1198).

Live: needs ``scripts/test-env.sh run --with home-assistant`` (``make test-env-home-assistant``).
Every read and write goes through Core's own list service with the **non-admin** user token.
``prepare_ha.py`` makes "Shopping list" and "Garage jobs". Item texts carry a random mark, so a
second run against the same Home Assistant starts clean enough.
"""

from __future__ import annotations

import uuid

import pytest
from services.house import connection
from services.house import ha_write
from services.house import lists

from tests.integration import _ha_guard as guard

pytest_plugins = ["tests.integration._ha_fixtures"]

SHOPPING = "todo.shopping_list"
GARAGE = "todo.garage_jobs"


@pytest.fixture(autouse=True)
def connected(monkeypatch, ha_user):
    """Home Assistant with the user token, and nothing on the admin's off-limits list."""
    monkeypatch.setattr(
        connection,
        "load_home_assistant",
        lambda: connection.HomeAssistantConnection(guard.ha_url(), guard.ha_user_token()),
    )
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset())
    lists._clear()
    yield
    lists._clear()


def _list(entity_id: str) -> lists.HouseList:
    return next(x for x in lists.read_lists(fresh=True) if x.entity_id == entity_id)


def _item(entity_id: str, text: str) -> lists.ListItem:
    return next(i for i in _list(entity_id).items if i.text == text)


def test_both_lists_are_read_shopping_first():
    found = lists.read_lists(fresh=True)
    ids = [x.entity_id for x in found]
    assert ids[0] == SHOPPING and GARAGE in ids
    for lst in found[:2]:
        assert lst.can_add and lst.can_tick and lst.readable


def test_add_tick_and_untick_keep_umlauts_and_emoji():
    mark = uuid.uuid4().hex[:8]
    text = f"Müsli 👨‍👩‍👧 {mark}"
    result = lists.add_items(SHOPPING, [text])
    assert result.added == (text,) and result.list_name == "Shopping list"
    assert lists.add_items(SHOPPING, [text.upper()]).added == ()

    item = _item(SHOPPING, text)
    assert item.uid and not item.done
    lists.set_done(SHOPPING, item.uid, True)
    assert _item(SHOPPING, text).done
    lists.set_done(SHOPPING, item.uid, False)
    assert not _item(SHOPPING, text).done
    assert text not in [i.text for i in _list(GARAGE).items]


def test_a_list_the_admin_put_off_limits_is_read_and_not_changed(monkeypatch):
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset({GARAGE}))
    lists._clear()
    garage = _list(GARAGE)
    assert garage.readable and not garage.can_add and not garage.can_tick
    text = f"oil {uuid.uuid4().hex[:8]}"
    with pytest.raises(lists.ListReadOnly):
        lists.add_items(GARAGE, [text])
    assert text not in [i.text for i in _list(GARAGE).items]
