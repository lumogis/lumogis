# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The family folder for a household of four, on real Postgres and real files (LUM-891)."""

from __future__ import annotations

import json
import os
import shutil
import time

import pytest
from qdrant_client.models import FieldCondition
from qdrant_client.models import Filter
from qdrant_client.models import MatchValue
from services.share_lock import share_document_lock
from tests.integration._pgguard import integration_dsn_or_skip

from services import family_folder
from services import family_sync
from services import projection
from tests import _family_household

pytestmark = pytest.mark.integration


@pytest.fixture
def home(monkeypatch, tmp_path):
    h = _family_household.build(monkeypatch, tmp_path, integration_dsn_or_skip())
    yield h
    h.close()


# ── following the folder ─────────────────────────────────────────────────────


def test_new_edited_renamed_and_deleted_files_show_up_in_family(home):
    home.write("trip.txt", "ferry at nine")
    home.save()
    home.sync()
    assert home.sees(home.ben) == {"trip.txt"}

    home.write("trip.txt", "ferry at ten")
    home.write("menu.txt", "soup")
    home.sync()
    assert home.found(home.ben)["trip.txt"] == "ferry at ten"
    assert home.sees(home.ben) == {"trip.txt", "menu.txt"}

    (home.root / "trip.txt").rename(home.root / "holiday.txt")
    home.sync()
    assert home.sees(home.ben) == {"holiday.txt", "menu.txt"}

    (home.root / "menu.txt").unlink()
    home.sync()
    assert home.sees(home.ben) == home.sees(home.anna) == {"holiday.txt"}


def test_a_member_without_family_access_never_sees_the_folder(home):
    home.write("trip.txt", "ferry")
    home.save()
    home.sync()
    assert home.sees(home.carl) == set()
    assert home.sees(home.ben) == {"trip.txt"}


def test_documents_outside_the_family_folder_stay_with_their_owner(home):
    home.write("Family/a.txt", "ours")
    home.write("Work/b.txt", "mine")
    home.save(path=str(home.root / "Family"))
    home.sync()
    assert home.sees(home.ben) == home.sees(home.dora) == {"Family/a.txt"}
    assert home.sees(home.anna) == {"Family/a.txt", "Work/b.txt"}


def test_an_unchanged_file_is_not_read_again(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    read = []
    monkeypatch.setattr("services.ingest._ingest_file_safe", lambda p, **k: read.append(p))
    home.sync()
    assert read == []


# ── nothing changes until an admin decides ───────────────────────────────────


def test_before_a_decision_a_run_does_nothing(home):
    home.write("a.txt", "one")
    home.sync()
    assert family_sync.request_sync() is False
    assert home.sees(home.anna) == home.sees(home.ben) == set()


def test_opting_in_shares_existing_documents_and_keeps_their_ids(home, monkeypatch):
    from services.ingest import ingest_folder

    home.write("a.txt", "one")
    ingest_folder(str(home.root), user_id=home.dora)
    before = home.doc_id(home.dora, "a.txt")
    assert home.sees(home.ben) == set()
    # Another account is configured, but dora's documents already exist.
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", home.anna)
    home.save(home.anna)
    home.sync()
    assert home.doc_id(home.dora, "a.txt") == before
    assert home.sees(home.ben) == {"a.txt"}


def test_keeping_it_private_follows_the_folder_without_sharing(home):
    home.write("a.txt", "one")
    home.save(mode="private")
    home.sync()
    assert home.sees(home.anna) == {"a.txt"}
    assert home.sees(home.ben) == home.sees(home.dora) == set()


# ── leaving Family ───────────────────────────────────────────────────────────


def test_turning_family_off_takes_copies_back_before_the_save_returns(home):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    assert home.save(mode="private") == 0
    assert home.sees(home.ben) == set()
    assert home.sees(home.anna) == {"a.txt"}


def test_marking_a_subfolder_only_me_takes_it_back_at_once_even_when_shared_by_hand(home):
    home.write("Taxes/t.txt", "income")
    home.write("a.txt", "one")
    home.save(mode="private")
    home.sync()
    home.by_hand(home.anna, "Taxes/t.txt")
    assert home.sees(home.ben) == {"Taxes/t.txt"}
    home.save(only_me=["Taxes"])
    assert home.sees(home.ben) == set()
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}
    assert home.sees(home.anna) == {"a.txt", "Taxes/t.txt"}


def test_another_admins_only_me_folder_is_theirs_alone(home):
    home.write("Dora/d.txt", "hers")
    home.write("a.txt", "one")
    home.save()
    home.sync()
    assert "Dora/d.txt" in home.sees(home.anna)
    home.save(home.dora, only_me=["Dora"])
    home.sync()
    assert home.sees(home.dora) == {"a.txt", "Dora/d.txt"}
    assert home.sees(home.anna) == home.sees(home.ben) == {"a.txt"}


def test_a_by_hand_share_survives_family_off_and_an_edit(home):
    home.write("a.txt", "one")
    home.save(mode="private")
    home.sync()
    home.by_hand(home.anna, "a.txt")
    home.save()
    home.sync()
    home.save(mode="private")
    home.write("a.txt", "two, longer")
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}
    assert home.found(home.ben)["a.txt"] == "two, longer"


def test_a_file_moved_into_an_only_me_folder_leaves_family(home):
    home.write("Taxes/t.txt", "income")
    home.write("pay.txt", "salary")
    home.save(only_me=["Taxes"])
    home.sync()
    (home.root / "pay.txt").rename(home.root / "Taxes/pay.txt")
    home.sync()
    assert home.sees(home.ben) == set()
    assert home.sees(home.anna) == {"Taxes/t.txt", "Taxes/pay.txt"}


# ── a missing "only me" folder ───────────────────────────────────────────────


@pytest.mark.parametrize("indexed_first", [True, False])
def test_a_renamed_only_me_folder_is_not_published(home, indexed_first):
    home.write("Taxes/t.txt", "income")
    home.write("a.txt", "one")
    home.save(only_me=["Taxes"])
    if indexed_first:
        home.sync()
    (home.root / "Taxes").rename(home.root / "Finance")
    home.write("Finance/t.txt", "income, edited meanwhile")
    home.sync()
    assert "Finance/t.txt" not in home.sees(home.ben) | home.sees(home.anna)
    home.save(only_me=["Finance"])
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}
    assert home.sees(home.anna) == {"a.txt", "Finance/t.txt"}


def test_swapping_a_private_and_a_family_folder_publishes_nothing(home):
    home.write("Taxes/x.txt", "income")
    home.write("Trips/x.txt", "ferry")
    home.save(only_me=["Taxes"])
    home.sync()
    (home.root / "Trips").rename(home.root / "Old")
    (home.root / "Taxes").rename(home.root / "Trips")
    home.sync()
    assert "income" not in home.found(home.ben).values()


def test_a_link_at_the_old_name_does_not_hide_the_move(home):
    home.write("Taxes/t.txt", "income")
    home.save(only_me=["Taxes"])
    (home.root / "Taxes").rename(home.root / "Finance")
    (home.root / "Taxes").symlink_to(home.root / "Finance")
    home.sync()
    assert home.sees(home.ben) == set()


def test_renaming_the_family_folder_and_picking_it_again_publishes_nothing_private(home):
    home.write("Fam/Taxes/t.txt", "income")
    home.save(path=str(home.root / "Fam"), only_me=["Taxes"])
    home.sync()
    (home.root / "Fam").rename(home.root / "Family")
    home.save(path=str(home.root / "Family"))
    home.sync()
    assert home.sees(home.ben) == set()


def test_a_mark_spelled_differently_from_the_listing_counts_as_missing(home, monkeypatch):
    """What a mount that ignores case does: the old spelling still opens the folder."""
    home.write("taxes/t.txt", "income")
    home.save()
    for name in ("lstat", "stat"):
        real = getattr(os, name)
        monkeypatch.setattr(
            os, name, lambda p, _real=real, **k: _real(str(p).replace("/Taxes", "/taxes"), **k)
        )
    assert (home.root / "Taxes").is_dir()
    assert not family_folder.folder_present(str(home.root / "Taxes"), str(home.root))


def test_a_link_into_a_private_folder_is_not_indexed(home):
    home.write("Taxes/t.txt", "income")
    home.save(only_me=["Taxes"])
    (home.root / "copy.txt").symlink_to(home.root / "Taxes/t.txt")
    (home.root / "Copies").symlink_to(home.root / "Taxes")
    listing = family_sync.list_files((str(home.root),))
    assert list(listing.files) == [str(home.root / "Taxes/t.txt")]
    home.sync()
    assert home.sees(home.ben) == set()
    assert home.sees(home.anna) == {"Taxes/t.txt"}


# ── a store that is down ─────────────────────────────────────────────────────


def _break(monkeypatch, obj, name):
    def down(*_a, **_k):
        raise ConnectionError("store is down")

    with_break = monkeypatch.context()
    m = with_break.__enter__()
    m.setattr(obj, name, down)
    return lambda: with_break.__exit__(None, None, None)


def test_a_save_says_so_when_copies_are_still_searchable_and_the_next_run_finishes(
    home, monkeypatch
):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    repair = _break(monkeypatch, home.vs, "delete_where")
    assert home.save(mode="private") == 1
    assert "a.txt" in home.found(home.ben)
    repair()
    home.sync()
    assert home.sees(home.ben) == set()


def test_a_delete_that_silently_did_nothing_is_noticed(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    with monkeypatch.context() as m:
        m.setattr(home.vs, "delete_where", lambda *_a, **_k: None)
        assert home.save(mode="private") == 1
        assert home.pg.fetch_one("SELECT 1 AS x FROM file_index WHERE folder_share IS NOT NULL")
    home.sync()
    assert home.sees(home.ben) == set()


def test_a_removal_with_the_search_index_down_is_finished_later(home, monkeypatch):
    home.write("a.txt", "one")
    home.write("b.txt", "two")
    home.save()
    home.sync()
    (home.root / "a.txt").unlink()
    repair = _break(monkeypatch, home.vs, "delete_where")
    home.sync()
    repair()
    home.sync()
    assert home.sees(home.ben) == home.sees(home.anna) == {"b.txt"}


def test_a_purge_left_half_done_is_finished_whoever_owned_it(home, monkeypatch):
    from services.document_purge import purge_document
    from services.ingest import ingest_folder

    home.write("a.txt", "one")
    ingest_folder(str(home.root), user_id=home.anna)
    ingest_folder(str(home.root), user_id=home.dora)
    dora_doc = home.doc_id(home.dora, "a.txt")
    repair = _break(monkeypatch, home.vs, "delete_where")
    assert purge_document(user_id=home.dora, document_id=dora_doc).partial
    repair()
    home.save()
    home.sync()
    assert home.sees(home.dora) == {"a.txt"}  # the family copy, once
    row = home.pg.fetch_one(
        "SELECT resolved_at FROM purged_documents WHERE document_id = %s", (dora_doc,)
    )
    assert row["resolved_at"] is not None


def test_a_stop_between_the_row_and_the_text_is_repaired(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    repair = _break(monkeypatch, projection, "_project_file_chunks")
    home.sync()
    assert home.found(home.ben) == {}
    repair()
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}


def test_a_stop_after_reading_a_changed_file_is_repaired(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    home.write("a.txt", "two, longer")
    with monkeypatch.context() as m:
        m.setattr("services.projection.reproject_shared_on_reingest", lambda *a, **k: False)
        home.sync()
    assert home.found(home.ben) == {}
    home.sync()
    assert home.found(home.ben) == {"a.txt": "two, longer"}


@pytest.mark.parametrize("stop", ["copy fails", "process ends"])
def test_a_stop_after_a_rescan_read_an_unchanged_file_is_repaired(home, monkeypatch, stop):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    home.pg.execute("UPDATE file_index SET ingest_version = 1 WHERE user_id = %s", (home.anna,))

    def ended(*_a, **_k):
        raise SystemExit

    with monkeypatch.context() as m:
        broken = ended if stop == "process ends" else lambda *a, **k: False
        m.setattr("services.projection.reproject_shared_on_reingest", broken)
        if stop == "process ends":
            with pytest.raises(SystemExit):
                home.sync(reread_older=True)
        else:
            home.sync(reread_older=True)
    assert home.found(home.ben) == {}
    home.sync()
    assert home.found(home.ben) == {"a.txt": "one"}


def test_old_text_is_not_shared_when_the_changed_file_cannot_be_read(home, monkeypatch):
    import config

    home.write("a.txt", "one, and a secret")
    home.write("b.txt", "unchanged")
    home.save(mode="private")
    home.sync()
    home.write("a.txt", "one")
    repair = _break(monkeypatch, config._instances["embedder"], "embed_batch")
    home.save()
    home.sync()
    assert home.sees(home.ben) == {"b.txt"}
    assert home.repeats_later()
    repair()
    home.sync()
    assert home.found(home.ben) == {"a.txt": "one", "b.txt": "unchanged"}


def test_an_embedder_outage_keeps_the_old_text_and_asks_for_another_run(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    home.write("a.txt", "two, longer")
    import config

    repair = _break(monkeypatch, config._instances["embedder"], "embed_batch")
    home.sync()
    assert home.found(home.ben) == {"a.txt": "one"}
    assert home.repeats_later()
    repair()
    home.sync()
    assert home.found(home.ben) == {"a.txt": "two, longer"}


# ── removing with care ───────────────────────────────────────────────────────


def _many(home, folder: str, n: int) -> None:
    for i in range(n):
        home.write(f"{folder}/{i:02}.txt", f"{folder} page {i}")


def test_an_empty_folder_leaves_family_but_keeps_the_documents(home):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    (home.root / "a.txt").unlink()
    home.sync()
    assert home.sees(home.ben) == set()
    assert home.sees(home.anna) == {"a.txt"}


def test_an_absent_folder_changes_nothing(home, tmp_path):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    home.root.rename(tmp_path / "unmounted")
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}


def test_a_mass_removal_leaves_family_and_waits_for_an_admin(home):
    _many(home, "Nas", 12)
    home.write("a.txt", "one")
    home.save()
    home.sync()
    for f in (home.root / "Nas").iterdir():
        f.unlink()
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}
    assert len(home.sees(home.anna)) == 13
    assert home.held() == 12
    # Adding files makes the loss a smaller share. The hold must not expire by itself.
    _many(home, "New", 60)
    home.sync()
    assert home.held() == 12
    home.sync(confirm_removals=True)
    assert home.held() == 0
    assert len(home.sees(home.anna)) == 61


def test_a_hold_ends_when_the_files_come_back(home, tmp_path):
    _many(home, "Nas", 12)
    home.write("a.txt", "one")
    home.save()
    home.sync()
    (home.root / "Nas").rename(tmp_path / "nas")
    home.sync()
    assert home.held() == 12
    (tmp_path / "nas").rename(home.root / "Nas")
    home.sync()
    assert home.held() == 0
    assert len(home.sees(home.ben)) == 13


def test_renaming_a_large_folder_is_not_held(home):
    _many(home, "Old", 30)
    home.save()
    home.sync()
    (home.root / "Old").rename(home.root / "New")
    home.sync()
    assert home.held() == 0
    assert home.sees(home.ben) == home.sees(home.anna) == {f"New/{i:02}.txt" for i in range(30)}


def test_a_rename_in_many_slices_is_still_a_rename(home, monkeypatch):
    _many(home, "Old", 12)
    home.save()
    home.sync()
    (home.root / "Old").rename(home.root / "New")
    monkeypatch.setattr(family_sync, "SLICE_S", -1.0)
    home.sync()
    assert home.held() == 0
    assert home.sees(home.ben) == home.sees(home.anna) == {f"New/{i:02}.txt" for i in range(12)}


def test_a_permission_error_does_not_remove(home, monkeypatch):
    home.write("Closed/a.txt", "one")
    home.write("b.txt", "two")
    home.save()
    home.sync()
    real_walk, real_lstat = os.walk, os.lstat

    def walk(top, **k):
        for d, dirs, files in real_walk(top, **k):
            dirs[:] = [x for x in dirs if x != "Closed"]
            yield d, dirs, files

    def lstat(p, **k):
        if "Closed/" in str(p):
            raise PermissionError(p)
        return real_lstat(p, **k)

    monkeypatch.setattr(os, "walk", walk)
    monkeypatch.setattr(os, "lstat", lstat)
    home.sync()
    assert home.sees(home.ben) == {"Closed/a.txt", "b.txt"}


def test_two_admins_copies_become_one(home):
    from services.ingest import ingest_folder

    home.write("a.txt", "one")
    home.write("b.txt", "two")
    ingest_folder(str(home.root), user_id=home.anna)
    ingest_folder(str(home.root), user_id=home.dora)
    home.save()
    home.sync()
    n = home.pg.fetch_one(
        "SELECT COUNT(*) AS n FROM file_index WHERE published_from IS NULL AND file_path LIKE %s",
        (f"{home.root}/%",),
    )
    assert n["n"] == 2
    assert home.sees(home.anna) == home.sees(home.dora) == {"a.txt", "b.txt"}


# ── racing with an admin ─────────────────────────────────────────────────────


def test_a_run_that_began_before_a_save_does_not_share(home, monkeypatch):
    home.write("Taxes/t.txt", "income")
    home.save()
    real = family_sync._read

    def read_then_save(r, path, *a):
        out = real(r, path, *a)
        home.save(only_me=["Taxes"])
        return out

    monkeypatch.setattr(family_sync, "_read", read_then_save)
    family_sync.run()
    assert home.sees(home.ben) == set()


def test_a_share_job_queued_before_the_mark_does_not_share(home):
    home.write("Taxes/t.txt", "income")
    home.save(mode="private")
    home.sync()
    home.save(only_me=["Taxes"])
    home.by_hand(home.anna, "Taxes/t.txt")  # the job runs only now
    assert home.sees(home.ben) == set()


def test_reading_again_never_puts_new_text_into_a_copy_that_should_be_gone(home, monkeypatch):
    path = home.write("Taxes/t.txt", "old")
    home.save()
    home.sync()
    repair = _break(monkeypatch, home.vs, "delete_where")
    assert home.save(only_me=["Taxes"]) == 1  # the copy's row is still there
    repair()
    path.write_text("secret income")
    home.do_job(home.anna, "ingest_watch_file", {"path": str(path)})
    assert home.found(home.ben) == {}


def test_a_job_the_old_watcher_left_behind_does_not_index_a_private_file(home):
    path = home.write("Dora/d.txt", "hers")
    home.save(home.dora, only_me=["Dora"])
    home.pg.execute("UPDATE library_spaces SET owner_user_id = %s", (home.anna,))
    home.do_job(home.anna, "ingest_watch_file", {"path": str(path)})
    home.do_job(home.anna, "ingest_folder", {"path": str(home.root)})
    assert home.sees(home.anna) == set()


def test_reading_again_does_not_follow_a_link_that_took_the_files_place(home):
    path = home.write("a.txt", "one")
    secret = home.write("Taxes/t.txt", "secret income")
    home.save(only_me=["Taxes"])
    home.sync()
    path.unlink()
    path.symlink_to(secret)
    home.do_job(home.anna, "ingest_watch_file", {"path": str(path)})
    assert "secret income" not in home.found(home.ben).values()


def test_a_decision_is_not_stored_without_its_run(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    repair = _break(monkeypatch, family_sync, "_enqueue")
    with pytest.raises(Exception):  # noqa: B017 - whatever the queue raises
        home.save(mode="private")
    repair()
    assert family_folder.get_settings().mode == "family"
    assert home.sees(home.ben) == {"a.txt"}


def test_the_queued_run_does_the_work(home):
    home.write("a.txt", "one")
    home.save()
    (job,) = home.jobs()
    payload = job["payload"]
    home.do_job(
        job["user_id"],
        "family_folder_sync",
        json.loads(payload) if isinstance(payload, str) else payload,
    )
    assert home.sees(home.ben) == {"a.txt"}


def test_an_old_job_does_not_read_a_file_that_became_someone_elses(home):
    path = home.write("Dora/d.txt", "before")
    home.save()
    home.sync()
    home.save(home.dora, only_me=["Dora"])
    path.write_text("what only Dora may read")
    home.do_job(home.anna, "ingest_watch_file", {"path": str(path)})
    assert home.found(home.anna)["Dora/d.txt"] == "before"
    home.sync()
    assert home.sees(home.anna) == set() and home.sees(home.dora) == {"Dora/d.txt"}


def test_without_the_gate_nothing_is_shared(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    repair = _break(monkeypatch, home.pg, "new_lock_connection")
    with pytest.raises(family_folder.GateBusy):
        family_sync.share(home.anna, str(home.root / "a.txt"))
    with pytest.raises(family_folder.GateBusy), share_document_lock(1, required=True):
        pass
    repair()


# ── asking for runs ──────────────────────────────────────────────────────────


def test_a_confirmation_is_not_swallowed_by_a_waiting_run(home):
    home.save()
    home.clear_jobs()
    assert family_sync.request_sync() is True
    assert family_sync.request_sync() is False
    assert family_sync.request_sync(confirm_removals=True) is True
    assert family_sync.request_sync(confirm_removals=True) is False
    assert [j["payload"]["confirm_removals"] for j in home.jobs()] == [False, True]


def test_a_second_run_waits_its_turn(home):
    from services.consolidation_lock import try_acquire_session_lock

    home.write("a.txt", "one")
    home.save()
    home.clear_jobs()
    with try_acquire_session_lock(family_folder.ADVISORY_KEY1, family_folder.RUN_KEY2):
        family_sync.run(reread_older=True)
    assert home.sees(home.anna) == set()
    assert [j["payload"]["reread_older"] for j in home.jobs()] == [True]


def test_rescan_reads_what_an_older_pipeline_indexed(home):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    home.pg.execute("UPDATE file_index SET ingest_version = 1 WHERE user_id = %s", (home.anna,))
    home.sync()
    version = "SELECT ingest_version AS v FROM file_index WHERE id = %s"
    doc = (home.doc_id(home.anna, "a.txt"),)
    assert home.pg.fetch_one(version, doc)["v"] == 1
    home.sync(reread_older=True)
    assert home.pg.fetch_one(version, doc)["v"] > 1
    assert home.sees(home.ben) == {"a.txt"}


def test_a_document_whose_names_could_not_be_read_is_read_again(home):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    home.pg.execute(
        "UPDATE file_index SET file_hash = '', source_mtime_ns = NULL WHERE user_id = %s",
        (home.anna,),
    )
    home.sync()
    row = home.pg.fetch_one(
        "SELECT file_hash, source_mtime_ns FROM file_index WHERE id = %s",
        (home.doc_id(home.anna, "a.txt"),),
    )
    assert row["file_hash"] and row["source_mtime_ns"]


def test_when_the_owner_is_gone_nothing_runs_until_an_admin_saves_again(home):
    home.write("a.txt", "one")
    home.save()
    home.pg.execute("DELETE FROM users WHERE id = %s", (home.anna,))
    home.sync()
    assert home.sees(home.ben) == set()
    home.save(home.dora)
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}
    assert home.doc_id(home.dora, "a.txt")


# ── noticing changes ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["event", "poll"])
def test_changes_reach_family_without_anyone_asking(home, monkeypatch, mode):
    """A real watcher on a real folder; only the queue worker is played by the test."""
    from services import family_watch

    monkeypatch.setattr(family_watch, "QUIET_S", 0.2)
    home.write("a.txt", "one")
    home.save()
    watch = family_watch.Watch(mode, (str(home.root),))
    now = time.monotonic()
    watch.tick(now)
    home.sync()
    steps = [
        (lambda: home.write("b.txt", "two"), {"a.txt", "b.txt"}),
        (lambda: (home.root / "b.txt").rename(home.root / "c.txt"), {"a.txt", "c.txt"}),
        (lambda: home.write("a.txt", "one, but longer"), {"a.txt", "c.txt"}),
        (lambda: (home.root / "c.txt").unlink(), {"a.txt"}),
    ]
    try:
        for change, expected in steps:
            home.clear_jobs()
            change()
            deadline = time.monotonic() + 10
            while not home.jobs():
                assert time.monotonic() < deadline, f"no run was asked for ({mode})"
                time.sleep(0.05)
                # Polling is due every minute; move its clock instead of waiting.
                now = now + 61 if mode == "poll" else time.monotonic()
                watch.tick(now)
            home.sync()
            assert home.sees(home.ben) == expected
            assert home.sees(home.carl) == set()
    finally:
        watch.stop()
    assert home.found(home.ben)["a.txt"] == "one, but longer"


# ── names from documents ─────────────────────────────────────────────────────


@pytest.fixture
def names(home, monkeypatch):
    """The knowledge graph is on, and every capitalised word of a text is a person in it."""
    from models.entities import ExtractedEntity

    import config

    def extract(text, *_a, **_k):
        words = {w.strip(".,") for w in text.split() if w[:1].isupper()}
        tags = [w.strip(".,") for w in text.split() if w.startswith("#")]
        return [
            ExtractedEntity(name=w, entity_type="PERSON", aliases=[], context_tags=tags)
            for w in sorted(words)
        ]

    monkeypatch.setattr("services.entities.extract_entities", extract)
    monkeypatch.setattr(config, "get_graph_mode", lambda: "service")

    def shared() -> set[str]:
        rows = home.pg.fetch_all(
            "SELECT name FROM entities WHERE scope = 'shared' AND user_id = %s", (home.anna,)
        )
        return {r["name"] for r in rows}

    return shared


def test_a_name_leaves_family_when_no_shared_document_mentions_it(home, names):
    home.write("a.txt", "dinner with Marta and Piotr")
    home.write("b.txt", "call Piotr")
    home.save()
    home.sync()
    assert names() == {"Marta", "Piotr"}
    home.write("a.txt", "dinner for two")
    home.sync()
    assert names() == {"Piotr"}
    home.save(mode="private")
    assert names() == set()


def test_a_name_left_behind_by_a_stop_is_settled_by_the_next_run(home, names, monkeypatch):
    from services import document_entity_cascade as cascade

    home.write("a.txt", "dinner with Marta")
    home.save()
    home.sync()

    def stopped(*_a, **_k):
        raise ConnectionError("stopped here")

    with monkeypatch.context() as m:
        m.setattr(cascade, "retract_unjustified_entities", stopped)
        m.setattr(cascade, "retract_document_entities", stopped)
        m.setattr(cascade, "retract_removed_entities_on_reingest", stopped)
        home.write("a.txt", "dinner for two")
        home.sync()
    home.sync()
    assert names() == set()


@pytest.mark.parametrize("how", ["mirror", "read again"])
def test_the_names_of_an_emptied_file_leave_family(home, names, how):
    path = home.write("a.txt", "dinner with Marta and Piotr")
    home.write("b.txt", "call Piotr")
    home.save()
    home.sync()
    path.write_text("")
    if how == "mirror":
        home.sync()
    else:
        home.do_job(home.anna, "ingest_watch_file", {"path": str(path)})
    assert names() == {"Piotr"}
    links = "SELECT 1 AS x FROM entity_relations WHERE evidence_id = %s"
    assert home.pg.fetch_all(links, (str(path),)) == []


def test_names_in_an_only_me_folder_are_never_shared(home, names):
    home.write("a.txt", "dinner with Marta")
    home.write("Taxes/t.txt", "invoice from Oskar")
    home.save(only_me=["Taxes"])
    home.sync()
    assert names() == {"Marta"}


# ── a family folder outside the configured library folders ───────────────────


def test_a_family_folder_elsewhere_is_shared_and_can_be_opened_by_chat(home, monkeypatch, tmp_path):
    """It was a library folder when it was chosen, and INGEST_PATHS changed since."""
    import json

    from services.tools import _read_file

    other = (tmp_path / "nas").resolve()
    (other / "Taxes").mkdir(parents=True)
    (other / "a.txt").write_text("from the NAS")
    (other / "Taxes" / "t.txt").write_text("secret")
    with monkeypatch.context() as m:
        m.setenv("FILESYSTEM_ROOT", str(other))
        home.save(path=str(other), only_me=["Taxes"])
    home.sync()
    assert set(home.found(home.ben).values()) == {"from the NAS"}

    def read(who, name):
        return json.loads(_read_file({"path": str(other / name)}, user_id=who))

    assert "from the NAS" in json.dumps(read(home.ben, "a.txt"))
    assert "error" in read(home.carl, "a.txt")
    assert "error" in read(home.ben, "Taxes/t.txt")
    assert "error" in read(home.dora, "Taxes/t.txt")


def test_what_only_private_files_say_about_a_name_stays_private(home, names, monkeypatch):
    from services import document_entity_cascade as cascade

    def tags():
        row = home.pg.fetch_one(
            "SELECT context_tags FROM entities WHERE scope = 'shared' AND user_id = %s",
            (home.anna,),
        )
        return row["context_tags"]

    home.write("a.txt", "dinner with Marta #friend")
    home.save()
    home.sync()
    assert tags() == ["#friend"]
    home.write("Taxes/t.txt", "invoice from Marta #oncologist")
    home.save(only_me=["Taxes"])
    home.sync()
    home.write("a.txt", "lunch with Marta #friend")
    monkeypatch.setattr(cascade, "_bare_mixed_entries", lambda *_a: None)  # not even for a moment
    home.sync()
    assert names() == {"Marta"} and tags() == []


def test_an_entry_shared_earlier_loses_what_a_new_private_folder_says(home, names):
    home.write("a.txt", "dinner with Marta #friend")
    home.write("Taxes/t.txt", "invoice from Marta #oncologist")
    home.save()
    home.sync()
    home.save(only_me=["Taxes"])
    row = home.pg.fetch_one(
        "SELECT context_tags FROM entities WHERE scope = 'shared' AND user_id = %s", (home.anna,)
    )
    assert row["context_tags"] == []


# ── second paths, moves and links ────────────────────────────────────────────


def test_a_second_path_to_an_only_me_folder_is_not_read(home, monkeypatch):
    """The same disk mounted twice, which a test cannot do: one folder is given two names."""
    home.write("a.txt", "one")
    home.write("Taxes/t.txt", "secret")
    twin = home.write("Mirror/Taxes/t.txt", "secret").parent
    real, taxes = family_sync._identity, str(home.root / "Taxes")
    monkeypatch.setattr(
        family_sync, "_identity", lambda p: real(taxes if str(p) == str(twin) else p)
    )
    home.save()
    home.save(home.dora, only_me=["Taxes"])
    home.sync()
    assert home.sees(home.ben) == home.sees(home.anna) == {"a.txt"}
    assert home.sees(home.dora) == {"a.txt", "Taxes/t.txt"}
    listing = family_sync.list_files((str(twin),), private=(taxes,))
    assert not listing.files, "a library folder that is itself the second path"


@pytest.mark.parametrize("mode", ["family", "private"])
def test_a_moved_only_me_folder_is_not_read_for_the_library_owner(home, mode):
    """Dora's files must not become Anna's documents, also beside the family folder."""
    family = {"mode": mode, "path": str(home.root / "Family")}
    home.write("Family/a.txt", "one")
    home.write("Family/Dora/d.txt", "hers")
    home.save(**family)
    home.save(home.dora, only_me=["Dora"], **family)
    home.sync()
    (home.root / "Family/Dora").rename(home.root / "Dora moved")
    home.write("Family/a.txt", "one, changed")
    home.sync()
    assert "hers" not in home.found(home.anna).values()
    assert "hers" not in home.found(home.ben).values()
    path = str(home.root / "Family/a.txt")
    home.do_job(home.anna, "ingest_watch_file", {"path": path})
    assert home.found(home.anna)["Family/a.txt"] == "one", "changed files wait too"


def test_a_folder_that_moved_and_left_a_link_leaves_family(home):
    home.write("a.txt", "one")
    home.write("Photos/p.txt", "beach")
    home.write("Private/x.txt", "x")
    home.save(only_me=["Private"])
    home.sync()
    (home.root / "Photos").rename(home.root / "Private/Photos")
    (home.root / "Photos").symlink_to(home.root / "Private/Photos")
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}
    assert home.sees(home.anna) == {"a.txt", "Private/x.txt", "Private/Photos/p.txt"}


def test_a_run_stops_reading_for_the_old_owner_when_an_admin_saves(home, monkeypatch):
    home.write("Dora/d.txt", "hers")
    home.save()
    handle = family_sync._handle_file

    def save_first(r, path, counter):
        monkeypatch.setattr(family_sync, "_handle_file", handle)
        home.save(home.dora, only_me=["Dora"])
        return handle(r, path, counter)

    monkeypatch.setattr(family_sync, "_handle_file", save_first)
    family_sync.run()
    assert home.found(home.anna) == {}
    home.sync()
    assert home.sees(home.dora) == {"Dora/d.txt"}


# ── one bad file, one bad service ────────────────────────────────────────────


def test_a_name_that_is_not_text_does_not_stop_the_others(home):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    (home.root / "a.txt").unlink()
    with open(os.fsencode(str(home.root)) + b"/b\xe9.txt", "w") as f:
        f.write("from an old zip file")
    home.write("z.txt", "last")
    home.sync()
    assert home.sees(home.ben) == home.sees(home.anna) == {"z.txt"}
    assert not home.repeats_later()


def _answers_500(*_a, **_k):
    """What the real embedder raises when the model runs out of memory."""
    import httpx

    request = httpx.Request("POST", "http://ollama/api/embed")
    raise httpx.HTTPStatusError("500", request=request, response=httpx.Response(500))


def test_a_failing_model_is_tried_again_and_a_broken_file_is_given_up(home, monkeypatch):
    import config

    embedder = config._instances["embedder"]
    home.write("a.txt", "one")
    home.save()
    with monkeypatch.context() as m:
        m.setattr(embedder, "embed_batch", _answers_500)
        home.sync()
        assert home.repeats_later()
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}

    home.write("a.txt", "two, broken")
    with monkeypatch.context() as m:
        m.setattr(embedder, "embed_batch", _answers_500)
        for _ in range(family_sync.MAX_READS):
            home.sync()
        assert not home.repeats_later()


def test_tries_do_not_count_while_a_service_is_away(home, monkeypatch):
    from qdrant_client.http.exceptions import ResponseHandlingException

    home.write("a.txt", "one")
    home.save()

    def unreachable(*_a, **_k):
        raise ResponseHandlingException(ConnectionError("refused"))

    with monkeypatch.context() as m:
        for name in ("upsert", "delete_where"):
            m.setattr(home.vs, name, unreachable)
        m.setattr(home.vs, "ping", lambda: False)
        for _ in range(family_sync.MAX_READS + 1):
            home.sync()
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}


def test_a_document_deleted_while_it_is_read_again_is_tried_again(home, monkeypatch):
    from services.document_purge import purge_document

    import config

    path = home.write("a.txt", "one")
    home.save(mode="private")
    home.sync()
    doc = home.doc_id(home.anna, "a.txt")
    embedder = config._instances["embedder"]
    real = embedder.embed_batch

    def delete_then_embed(texts):
        purge_document(user_id=home.anna, document_id=doc, keep_file=True)
        return real(texts)

    home.write("a.txt", "one, changed")
    with monkeypatch.context() as m:
        m.setattr(embedder, "embed_batch", delete_then_embed)
        home.sync()
    assert home.repeats_later()
    assert str(path) not in family_sync._given_up
    home.sync()
    assert home.listed(home.anna) == {"a.txt"}


def test_a_document_that_cannot_be_shared_does_not_keep_deleted_ones(home):
    for name in ("bad", "a", "b"):
        home.write(f"{name}.txt", name)
    home.save(mode="private")
    home.sync()
    home.by_hand(home.anna, "a.txt")
    home.vs.delete_where(
        "documents",
        {"must": [{"key": "file_path", "match": {"value": str(home.root / "bad.txt")}}]},
    )
    home.save()
    (home.root / "a.txt").unlink()
    home.sync()
    assert home.repeats_later(), "bad.txt has no text to copy"
    assert set(home.found(home.ben)) == {"b.txt"}
    assert "a.txt" not in home.listed(home.anna)


def test_a_moved_file_that_cannot_be_read_yet_is_not_taken_for_lost(home, monkeypatch):
    import config

    home.write("a.txt", "one")
    home.write("b.txt", "two")
    home.save()
    home.sync()
    (home.root / "a.txt").rename(home.root / "c.txt")
    repair = _break(monkeypatch, config._instances["embedder"], "embed_batch")
    home.sync()
    assert "a.txt" in home.listed(home.anna) and "a.txt" not in home.listed(home.ben)
    repair()
    home.sync()
    assert home.sees(home.ben) == home.sees(home.anna) == {"b.txt", "c.txt"}


def test_a_failed_leave_is_repeated_without_a_watcher(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    repair = _break(monkeypatch, home.vs, "delete_where")
    assert home.save(mode="private") == 1
    home.sync()
    repair()
    assert home.repeats_later()


def test_reading_again_puts_no_new_text_into_a_copy_family_should_have_lost(home, monkeypatch):
    path = home.write("a.txt", "one")
    home.save()
    home.sync()
    repair = _break(monkeypatch, home.vs, "delete_where")
    assert home.save(mode="private") == 1
    repair()
    path.write_text("new secret")
    home.do_job(home.anna, "ingest_watch_file", {"path": str(path)})
    assert "new secret" in home.found(home.anna).values()
    assert "new secret" not in home.found(home.ben).values()


def test_an_unmounted_disk_does_not_end_a_hold(home, tmp_path):
    _many(home, "Nas", 60)
    home.save()
    home.sync()
    for i in range(15):
        (home.root / f"Nas/{i:02}.txt").unlink()
    home.sync()
    assert home.held() == 15
    _many(home, "More", 40)
    home.sync()
    away = tmp_path / "away"
    home.root.rename(away)
    home.root.mkdir()
    home.sync()
    assert home.held() == 15
    home.root.rmdir()
    away.rename(home.root)
    home.sync()
    assert home.held() == 15 and len(home.listed(home.anna)) == 100


def test_files_shared_by_hand_leave_family_when_many_are_deleted(home):
    _many(home, "Nas", 12)
    home.write("a.txt", "one")
    home.save(mode="private")
    home.sync()
    for i in range(12):
        home.by_hand(home.anna, f"Nas/{i:02}.txt")
    home.save()
    home.sync()
    for f in (home.root / "Nas").iterdir():
        f.unlink()
    home.sync()
    assert home.held() == 12 and home.sees(home.ben) == {"a.txt"}


def test_editing_an_entry_does_not_show_what_private_files_say(home, names):
    from auth import UserContext

    from services import document_entity_cascade as cascade
    from services import entity_edit

    actor = UserContext(user_id=home.anna, is_authenticated=True)

    def entry(scope):
        return home.pg.fetch_one(
            "SELECT * FROM entities WHERE scope = %s AND user_id = %s", (scope, home.anna)
        )

    path = home.write("a.txt", "call Piotr")
    home.write("Private/p.txt", "Piotr #divorce")
    home.save(only_me=["Private"])
    home.sync()
    assert entry("personal")["context_tags"] == ["#divorce"]
    entity_edit._refresh_shared_projections(entry("personal"), actor)
    assert entry("shared")["context_tags"] == []
    # A split entry gets its Family copy through the documents it took along.
    cascade.share_entry_via_documents(entry("personal"), actor=actor, file_paths=[str(path)])
    assert entry("shared")["context_tags"] == []


def test_confirming_ends_a_hold_also_while_another_folder_is_empty(home, monkeypatch, tmp_path):
    other = (tmp_path / "other").resolve()
    other.mkdir()
    (other / "o.txt").write_text("other")
    monkeypatch.setenv("INGEST_PATHS", json.dumps([str(home.root), str(other)]))
    _many(home, "Nas", 12)
    home.write("a.txt", "one")
    home.save()
    home.sync()
    (other / "o.txt").unlink()
    for f in (home.root / "Nas").iterdir():
        f.unlink()
    home.sync()
    assert home.held() == 12
    home.sync(confirm_removals=True)
    assert home.held() == 0


def test_a_rescan_keeps_its_wishes_while_models_download(home, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    monkeypatch.setattr("services.ollama_model_install.jobs_may_run", lambda: False)
    family_sync.run(confirm_removals=True, reread_older=True)
    payload = json.dumps([j["payload"] for j in home.jobs()])
    assert payload.count("true") == 2, payload


def test_a_moved_file_keeps_its_document_while_names_cannot_be_read(home, monkeypatch):
    from services import ingest

    home.write("a.txt", "one")
    home.save()
    home.sync()
    (home.root / "a.txt").rename(home.root / "b.txt")

    def unavailable(*_a, **_k):
        raise ingest.NameRulesUnavailable("down")

    with monkeypatch.context() as m:
        m.setattr("services.entities.extract_entities", unavailable)
        home.sync()
    assert "a.txt" in home.listed(home.anna)
    home.sync()
    assert home.sees(home.ben) == home.sees(home.anna) == {"b.txt"}


# ── a folder that takes a private folder's name ──────────────────────────────


@pytest.mark.parametrize("seen_missing", [True, False])
@pytest.mark.parametrize("indexed_first", [True, False])
def test_a_new_folder_at_the_old_name_does_not_publish_the_renamed_one(
    home, seen_missing, indexed_first
):
    home.write("Private/p.txt", "secret")
    home.write("a.txt", "one")
    home.save(only_me=["Private"])
    if indexed_first:
        home.sync()
    (home.root / "Private").rename(home.root / "Old")
    if seen_missing:
        home.sync()
    home.write("Private/new.txt", "fresh")
    for _ in range(3):  # reading the new folder must not make it pass for the old one
        home.sync()
    home.save()  # neither does saving something else, with or without the list
    home.save(only_me=["Private"])
    home.sync()
    assert "secret" not in home.found(home.ben).values()
    path = str(home.root / "Private/new.txt")
    home.do_job(home.anna, "ingest_watch_file", {"path": path})
    assert "fresh" not in home.found(home.anna).values()

    home.save(only_me=["Private", "Old"], accept_replaced=True)
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}
    assert home.sees(home.anna) == {"a.txt", "Private/new.txt", "Old/p.txt"}


def test_a_mount_that_numbers_folders_anew_keeps_working(home):
    home.write("Private/p.txt", "secret")
    home.write("Private/q.txt", "more")
    home.write("Private/r.txt", "untouched")
    home.write("a.txt", "one")
    home.save(only_me=["Private"])
    home.sync()
    renumber = "UPDATE library_private_folders SET folder_id = 'other'"
    home.pg.execute(renumber)
    home.write("Private/q.txt", "more, edited")
    home.write("b.txt", "two")
    home.sync()
    assert home.sees(home.ben) == {"a.txt", "b.txt"}
    (home.root / "Private/p.txt").unlink()  # the new number was stored, so this is no doubt
    home.write("c.txt", "three")
    home.sync()
    assert home.sees(home.ben) == {"a.txt", "b.txt", "c.txt"}

    home.pg.execute(renumber)
    (home.root / "Private/q.txt").unlink()
    home.write("d.txt", "four")
    home.sync()
    assert "d.txt" not in home.sees(home.ben), "nothing shows that it is the same folder"


def test_same_names_with_other_contents_are_not_the_same_folder(home):
    home.write("Private/p.txt", "secret")
    home.save(only_me=["Private"])
    home.sync()
    (home.root / "Private").rename(home.root / "Old")
    path = home.write("Private/p.txt", "something else")
    home.sync()
    # An older "Read again" job must not make the new folder pass for the old one either.
    home.do_job(home.anna, "ingest_watch_file", {"path": str(path)})
    home.sync()
    assert home.sees(home.ben) == set()
    assert home.found(home.anna) == {"Private/p.txt": "secret"}


def test_a_folder_renamed_while_a_run_starts_is_not_read_for_the_owner(home, monkeypatch):
    home.write("Private/p.txt", "secret")
    home.save(home.anna)
    home.save(home.dora, only_me=["Private"])
    real = family_sync.list_files

    def rename_first(*a, **k):
        if (home.root / "Private").exists():
            (home.root / "Private").rename(home.root / "Old")
        return real(*a, **k)

    monkeypatch.setattr(family_sync, "list_files", rename_first)
    home.sync()
    assert home.found(home.anna) == home.found(home.ben) == {}


def test_deleting_an_admin_does_not_publish_their_private_folder(home):
    """Whatever deletes an account goes by ``user_id``; the setting must outlive it."""
    home.write("Private/p.txt", "secret")
    home.write("a.txt", "one")
    home.save()
    home.save(home.dora, only_me=["Private"])
    home.sync()
    tables = home.pg.fetch_all(
        "SELECT c.table_name AS t FROM information_schema.columns c "
        "JOIN information_schema.tables t USING (table_schema, table_name) "
        "WHERE c.table_schema = 'public' AND c.column_name = 'user_id' "
        "AND t.table_type = 'BASE TABLE'"
    )
    assert "file_index" in {r["t"] for r in tables}
    for r in tables:
        home.pg.execute(f"DELETE FROM {r['t']} WHERE user_id = %s", (home.dora,))
    home.pg.execute("DELETE FROM users WHERE id = %s", (home.dora,))
    home.vs.delete_where("documents", {"must": [{"key": "user_id", "match": {"value": home.dora}}]})
    home.write("Private/p.txt", "secret, edited")
    home.sync()
    assert home.sees(home.ben) == home.sees(home.anna) == {"a.txt"}


def test_a_private_folder_that_was_renamed_and_copied_back_is_noticed(home):
    home.write("Private/p.txt", "secret")
    home.save(only_me=["Private"])
    home.sync()
    (home.root / "Private").rename(home.root / "Old")
    shutil.copytree(home.root / "Old", home.root / "Private")  # keeps the file times
    home.write("Old/unread.txt", "secret too")
    for _ in range(2):
        home.sync()
    assert home.sees(home.ben) == set()


@pytest.mark.parametrize("deleted", [True, False])
def test_copies_left_by_a_deleted_library_owner_do_not_stay(home, deleted):
    """As deleting an account with "keep what was shared" leaves them."""
    path = home.write("a.txt", "old text")
    home.write("b.txt", "two")
    home.save()
    home.sync()
    for rel in ("a.txt", "b.txt"):
        old = home.doc_id(home.anna, rel)
        copy = home.pg.fetch_one("SELECT id FROM file_index WHERE published_from = %s", (old,))
        home.pg.execute("UPDATE file_index SET published_from = id WHERE id = %s", (copy["id"],))
        home.vs._client.set_payload(
            "documents",
            {"published_from": copy["id"]},
            points=Filter(
                must=[
                    FieldCondition(key="published_from", match=MatchValue(value=old)),
                    FieldCondition(key="scope", match=MatchValue(value="shared")),
                ]
            ),
        )
        home.vs.delete_where(
            "documents",
            {
                "must": [
                    {"key": "user_id", "match": {"value": home.anna}},
                    {"key": "scope", "match": {"value": "personal"}},
                ]
            },
        )
    home.pg.execute(
        "DELETE FROM file_index WHERE user_id = %s AND scope = 'personal'", (home.anna,)
    )
    home.pg.execute("DELETE FROM users WHERE id = %s", (home.anna,))
    if deleted:
        path.unlink()
    else:
        path.write_text("new text")
    home.save(home.dora)
    home.sync()
    hits = home.vs.search(
        "documents",
        [1.0] * _family_household.DIM,
        limit=50,
        threshold=0.0,
        filter={"must": [{"key": "scope", "match": {"value": "shared"}}]},
    )
    texts = sorted(h["payload"]["text"] for h in hits)
    assert texts == (["two"] if deleted else ["new text", "two"])
    # Other live tests leave shared documents in this database; count only this folder's.
    rows = home.pg.fetch_all(
        "SELECT id FROM file_index WHERE scope = 'shared' AND starts_with(file_path, %s)",
        (str(home.root),),
    )
    assert len(rows) == len(texts)


# ── the family folder on a disk that is not connected ────────────────────────


def _disk_off(home, tmp_path, folder, mount: str = "empty") -> None:
    """``folder`` moves out of the library and, unless ``absent``, a mount point stays.

    The new folder is made while the old one exists, so their numbers differ.
    """
    folder.rename(tmp_path / "disk")
    if mount != "absent":
        folder.mkdir()
    if mount == "hidden_file":
        (folder / ".keep").write_text("")


def _disk_on(tmp_path, folder) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    (tmp_path / "disk").rename(folder)


def _family_subfolder(home, files: int = 1):
    """``Fam`` is the family folder, with a library file beside it; synced."""
    for i in range(files):
        home.write(f"Fam/{i:02}.txt", f"page {i}")
    home.write("beside.txt", "mine")
    fam = home.root / "Fam"
    home.save(path=str(fam))
    home.sync()
    assert len(home.sees(home.ben)) == files
    return fam


@pytest.mark.parametrize("mount", ["absent", "empty", "hidden_file"])
def test_a_family_subfolder_on_a_missing_disk_keeps_its_documents(
    home, monkeypatch, tmp_path, mount
):
    fam = _family_subfolder(home)
    before = home.doc_id(home.anna, "Fam/00.txt")
    _disk_off(home, tmp_path, fam, mount)
    home.sync()
    home.sync()
    assert home.sees(home.ben) == {"Fam/00.txt"}
    assert home.sees(home.anna) == {"Fam/00.txt", "beside.txt"}
    assert home.held() == 0

    _disk_on(tmp_path, fam)
    read = []
    monkeypatch.setattr("services.ingest._ingest_file_safe", lambda p, **k: read.append(p))
    home.sync()
    assert read == []
    assert home.doc_id(home.anna, "Fam/00.txt") == before


def test_a_missing_disk_with_many_files_holds_nothing(home, tmp_path):
    fam = _family_subfolder(home, files=12)
    _disk_off(home, tmp_path, fam)
    home.sync()
    assert home.held() == 0
    assert len(home.sees(home.ben)) == 12


def test_the_last_file_deleted_on_purpose_leaves_family(home):
    fam = _family_subfolder(home)
    (fam / "00.txt").unlink()
    home.sync()
    assert home.sees(home.ben) == set()
    assert home.sees(home.anna) == {"beside.txt"}
    assert home.held() == 0


def test_one_deleted_file_of_several_leaves_family_alone(home):
    fam = _family_subfolder(home, files=3)
    (fam / "01.txt").unlink()
    home.sync()
    assert home.sees(home.ben) == {"Fam/00.txt", "Fam/02.txt"}


def test_saving_while_the_disk_is_off_does_not_take_the_mount_point_for_the_folder(home, tmp_path):
    fam = _family_subfolder(home)
    _disk_off(home, tmp_path, fam)
    home.save(path=str(fam))
    home.sync()
    assert home.sees(home.ben) == {"Fam/00.txt"}


def test_an_install_from_before_the_update_keeps_its_documents(home, tmp_path):
    fam = _family_subfolder(home)
    home.pg.execute("UPDATE library_spaces SET folder_id = ''")
    _disk_off(home, tmp_path, fam)
    home.sync()
    assert home.sees(home.ben) == {"Fam/00.txt"}
    _disk_on(tmp_path, fam)
    home.sync()
    (fam / "00.txt").unlink()
    home.sync()
    assert home.sees(home.ben) == set()


def test_turning_family_off_while_the_disk_is_off_keeps_the_owners_documents(home, tmp_path):
    fam = _family_subfolder(home)
    before = home.doc_id(home.anna, "Fam/00.txt")
    _disk_off(home, tmp_path, fam)
    home.save(path=str(fam), mode="private")
    assert home.sees(home.ben) == set()
    home.sync()
    assert home.sees(home.anna) == {"Fam/00.txt", "beside.txt"}

    _disk_on(tmp_path, fam)
    home.save(path=str(fam))
    home.sync()
    assert home.sees(home.ben) == {"Fam/00.txt"}
    assert home.doc_id(home.anna, "Fam/00.txt") == before


def test_choosing_another_folder_while_the_disk_is_off_takes_the_copies_back(home, tmp_path):
    fam = _family_subfolder(home)
    home.write("Other/o.txt", "other")
    _disk_off(home, tmp_path, fam)
    home.save(path=str(home.root / "Other"))
    assert home.sees(home.ben) == set()


def test_the_remembered_number_belongs_to_the_chosen_folder(home):
    fam = _family_subfolder(home)
    home.write("Other/o.txt", "other")
    home.save(path=str(home.root / "Other"))
    assert family_folder.get_settings().folder_id == ""
    # A run that listed the old folder finishes late.
    family_folder.remember_family_folder(str(fam), str(fam.stat().st_ino))
    assert family_folder.get_settings().folder_id == ""


def test_a_confirmation_does_not_remove_what_is_on_a_missing_disk(home, tmp_path):
    fam = _family_subfolder(home, files=12)
    _disk_off(home, tmp_path, fam)
    home.sync(confirm_removals=True)
    assert len(home.sees(home.ben)) == 12


def test_a_family_folder_that_is_the_library_folder_can_be_on_a_missing_disk(home, tmp_path):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    _disk_off(home, tmp_path, home.root)
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}


def test_a_disk_that_goes_away_right_after_the_listing_removes_nothing(home, monkeypatch, tmp_path):
    fam = _family_subfolder(home)
    real = family_sync.list_files

    def then_unplug(roots, **kw):
        found = real(roots, **kw)
        if kw.get("limit") is None and not (tmp_path / "disk").exists():
            _disk_off(home, tmp_path, fam)
        return found

    monkeypatch.setattr(family_sync, "list_files", then_unplug)
    home.sync()
    home.sync()
    assert (tmp_path / "disk").exists()
    assert home.sees(home.ben) == {"Fam/00.txt"}


def test_a_mount_point_is_not_remembered_as_the_family_folder(home, monkeypatch, tmp_path):
    fam = _family_subfolder(home)
    number = family_folder.get_settings().folder_id
    assert number == str(fam.stat().st_ino)
    real = family_sync.family_folder_away

    def then_unplug(layout):
        away = real(layout)
        if not (tmp_path / "disk").exists():
            _disk_off(home, tmp_path, fam)
        return away

    monkeypatch.setattr(family_sync, "family_folder_away", then_unplug)
    home.sync()
    assert (tmp_path / "disk").exists()
    assert family_folder.get_settings().folder_id == number
    home.sync()
    assert home.sees(home.ben) == {"Fam/00.txt"}


def _folder_warning() -> str:
    from services import data_folders

    return " ".join(w.message for w in data_folders.library_folder_warnings())


def test_the_health_page_names_a_family_folder_on_a_missing_disk(home, tmp_path):
    fam = _family_subfolder(home)
    assert _folder_warning() == ""
    _disk_off(home, tmp_path, fam)
    message = _folder_warning()
    assert str(fam) in message and "choose it under its new name" in message
    _disk_on(tmp_path, fam)

    _disk_off(home, tmp_path, home.root)
    message = _folder_warning()
    assert str(home.root) in message and str(fam) not in message


def test_the_data_check_skips_a_family_folder_on_a_missing_disk(home, tmp_path):
    from services.integrity import checks

    from services import data_folders

    fam = _family_subfolder(home)
    _disk_off(home, tmp_path, fam)
    (home.root / "beside.txt").unlink()
    stats = checks.RunStats()
    missing = [d.path for d in checks.iter_file_missing(stats) if d.user_id == home.anna]
    assert missing == [str(home.root / "beside.txt")]
    assert stats.skipped_library_likes == [data_folders.like_prefix(fam)]
