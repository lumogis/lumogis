# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Deleting the member who owns the family folder's documents (LUM-188, LUM-891).

Skips while the family folder is not in the tree, and when Postgres is unreachable.
"""

from __future__ import annotations

import pytest
from auth import UserContext
from tests.integration._pgguard import integration_dsn_or_skip

from services import embedding_readiness
from services import kept_items
from services import user_erasure
from services import user_export

pytest.importorskip("services.family_folder", reason="the family folder (LUM-891) is not here")


@pytest.fixture
def home(monkeypatch, tmp_path):
    from services import media_storage
    from services import routines
    from tests import _family_household

    h = _family_household.build(monkeypatch, tmp_path, integration_dsn_or_skip())
    for name in embedding_readiness._EMBED_COLLECTIONS:
        if name not in ("documents", "conversations", "entities"):
            h.vs.create_collection(name, _family_household.DIM)
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", tmp_path / "captures")
    monkeypatch.setattr(routines, "_OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path / "exports")
    yield h
    users = [h.anna, h.ben, h.carl, h.dora]
    h.pg.execute("DELETE FROM member_erasures WHERE erased_user_id = ANY(%s)", (users,))
    h.close()


def test_the_owner_setting_blocks_only_until_an_admin_decides(home, monkeypatch):
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", home.anna)
    with pytest.raises(user_erasure.InboxOwnerError):
        user_erasure.erase_member(home.anna, by_admin_user_id=home.dora)

    home.save()
    monkeypatch.setenv("INBOX_OWNER_USER_ID", home.anna)
    with pytest.raises(user_erasure.InboxOwnerError):
        user_erasure.erase_member(home.anna, by_admin_user_id=home.dora)

    monkeypatch.delenv("INBOX_OWNER_USER_ID")
    receipt = user_erasure.erase_member(home.anna, by_admin_user_id=home.dora)
    assert receipt.status == "complete", receipt.warnings


def test_the_family_keeps_its_folder_and_a_new_owner_takes_over(home):
    from services.admin_unshare import admin_unshare

    from services import family_folder

    home.write("a.txt", "old text")
    private = home.write("Private/p.txt", "secret")
    home.save(only_me=["Private"])
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}

    receipt = user_erasure.erase_member(home.anna, by_admin_user_id=home.dora)
    assert receipt.status == "complete", receipt.warnings
    assert receipt.kept_shared == {"file_index": 1}
    assert home.sees(home.ben) == {"a.txt"}
    assert home.found(home.dora) == {"a.txt": "old text"}
    assert private.exists() and (home.root / "a.txt").exists()

    # The kept copy follows its file, so it can be neither given away nor unshared by hand.
    kept = home.pg.fetch_one("SELECT id FROM file_index WHERE user_id = %s", (home.anna,))["id"]
    dora = UserContext(user_id=home.dora, is_authenticated=True, role="admin")
    with pytest.raises(kept_items.InLibraryFolder):
        kept_items.transfer(actor=dora, resource="files", pk=str(kept), to_user_id=home.ben)
    with pytest.raises(family_folder.InFamilyFolder):
        admin_unshare(actor=dora, resource="files", pk=str(kept))

    # An admin saves again: they own the documents now, once each, and nothing private leaks.
    home.write("a.txt", "new text")
    home.save(home.dora)
    home.sync()
    assert home.found(home.ben) == {"a.txt": "new text"}
    assert home.sees(home.ben) == {"a.txt"}
    copies = home.pg.fetch_all(
        "SELECT user_id FROM file_index WHERE scope = 'shared' AND file_path = %s",
        (str(home.root / "a.txt"),),
    )
    assert [c["user_id"] for c in copies] == [home.dora]
