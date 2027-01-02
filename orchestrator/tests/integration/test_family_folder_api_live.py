# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The family folder over HTTP: who may set it, what it answers, and what it refuses (LUM-891)."""

from __future__ import annotations

import shutil

import pytest
from fastapi.testclient import TestClient
from tests.integration._pgguard import integration_dsn_or_skip

from tests import _family_household

pytestmark = pytest.mark.integration

URL = "/api/v1/admin/family-folder"


@pytest.fixture
def home(monkeypatch, tmp_path):
    h = _family_household.build(monkeypatch, tmp_path, integration_dsn_or_skip())
    yield h
    h.close()


@pytest.fixture
def http(home):
    import main

    # The answer a client gets when the server fails is part of what is tested.
    return TestClient(main.app, raise_server_exceptions=False)


def _as(home, who: str) -> dict:
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(who, home._role(who))}"}


def _put(home, http, who=None, **body):
    body.setdefault("mode", "family")
    body.setdefault("path", str(home.root))
    return http.put(URL, json=body, headers=_as(home, who or home.anna))


def _error(resp) -> str:
    return resp.json()["detail"]["error"]


# -- who --------------------------------------------------------------------


@pytest.mark.parametrize("call", [("get", URL), ("get", f"{URL}/preview?path=/x"), ("put", URL)])
def test_members_cannot_see_or_change_the_setting(home, http, call):
    method, url = call
    kw = {"json": {"mode": "private"}} if method == "put" else {}
    assert getattr(http, method)(url, headers=_as(home, home.ben), **kw).status_code == 403
    assert getattr(http, method)(url, **kw).status_code == 401


# -- the setting ------------------------------------------------------------


def test_an_install_nobody_decided_about_says_so(home, http):
    home.write("a.txt", "one")
    body = http.get(URL, headers=_as(home, home.anna)).json()
    assert body["mode"] == "undecided" and body["choice_pending"] is True
    assert body["candidates"] == [str(home.root)]
    assert body["status"]["state"] == "undecided"


def test_saving_shares_the_folder_and_reports_how_it_is_doing(home, http):
    home.write("a.txt", "one")
    home.write("Taxes/t.txt", "secret")
    resp = _put(home, http, only_me=["Taxes"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"]["state"] == "scanning"
    home.sync()
    assert home.sees(home.ben) == {"a.txt"}

    body = http.get(URL, headers=_as(home, home.dora)).json()
    assert body["mode"] == "family" and body["choice_pending"] is False
    assert body["path"] == str(home.root)
    assert body["owner"]["user_id"] == home.anna and body["owner"]["exists"]
    (mark,) = body["only_me"]
    assert (mark["path"], mark["mine"], mark["exists"]) == ("Taxes", False, True)
    assert mark["owner_label"] == home.anna
    assert body["status"]["state"] == "ok"
    assert (body["status"]["documents"], body["status"]["shared_documents"]) == (2, 1)
    assert body["status"]["last_checked_at"]


def test_the_state_names_what_needs_an_admin(home, http):
    from services import family_folder

    def state():
        return http.get(URL, headers=_as(home, home.anna)).json()["status"]["state"]

    for i in range(12):
        home.write(f"f{i}.txt", f"text {i}")
    home.write("Taxes/t.txt", "secret")
    home.save(only_me=["Taxes"])
    home.sync()
    assert state() == "ok"
    for i in range(12):
        (home.root / f"f{i}.txt").unlink()
    home.sync()
    assert state() == "removals_held"
    (home.root / "Taxes").rename(home.root / "Tax")
    assert state() == "only_me_missing"
    home.root.rename(home.root.with_name("elsewhere"))
    assert state() == "folder_missing"
    home.root.mkdir()
    assert state() == "folder_missing"  # an empty mount point
    home.pg.execute("UPDATE library_spaces SET owner_user_id = 'nobody'")
    assert state() == "owner_missing"
    assert family_folder.get_settings().held_removals == 12


@pytest.mark.parametrize("mode", ["family", "private"])
@pytest.mark.parametrize("mount", ["absent", "empty", "hidden_file"])
def test_a_family_folder_on_a_missing_disk_is_reported(home, http, tmp_path, mode, mount):
    def state():
        return http.get(URL, headers=_as(home, home.anna)).json()["status"]["state"]

    home.write("Fam/a.txt", "one")
    home.write("beside.txt", "mine")
    fam = home.root / "Fam"
    home.save(path=str(fam), mode=mode)
    home.sync()
    fam.rename(tmp_path / "disk")
    if mount != "absent":
        fam.mkdir()
    if mount == "hidden_file":
        (fam / ".keep").write_text("")
    home.sync()
    assert state() == "folder_missing"

    shutil.rmtree(fam, ignore_errors=True)
    (tmp_path / "disk").rename(fam)
    home.sync()
    assert state() == "ok"
    (fam / "a.txt").unlink()
    home.sync()
    assert state() == "ok"


def test_the_index_is_not_pruned_while_the_family_folder_is_away(home, http, monkeypatch, tmp_path):
    from services import data_folders

    # The data folders are not this test's subject; the library warning stays real.
    ok = data_folders.FolderResult(data_folders.data_folders()[0], "ok")
    monkeypatch.setattr(data_folders, "check_data_folders", lambda **_k: [ok])
    home.write("Fam/a.txt", "one")
    home.write("beside.txt", "mine")
    fam = home.root / "Fam"
    home.save(path=str(fam))
    home.sync()
    assert data_folders.live_status()[1] == []
    fam.rename(tmp_path / "disk")
    fam.mkdir()
    resp = http.post("/settings/prune", headers=_as(home, home.anna))
    assert resp.status_code == 409, resp.text
    assert home.doc_id(home.anna, "Fam/a.txt")


@pytest.mark.parametrize(
    "path",
    [
        "library",
        "",
        "/",
        "/etc",
        "{root}/..",
        "{root}/none",
        "{root}/a.txt",
        "/usr",
        "{work}",
        "{tmp}",
    ],
)
def test_a_folder_that_cannot_be_used_is_refused_with_a_reason(home, http, tmp_path, path):
    home.write("a.txt", "one")
    path = path.format(root=home.root, work=tmp_path / "workspace", tmp=tmp_path)
    for resp in (
        _put(home, http, path=path),
        http.get(f"{URL}/preview", params={"path": path}, headers=_as(home, home.anna)),
    ):
        assert resp.status_code == 422 and _error(resp) == "invalid_folder"
        assert resp.json()["detail"]["message"]
    assert http.get(URL, headers=_as(home, home.anna)).json()["mode"] == "undecided"


@pytest.mark.parametrize(
    "entry", ["../workspace", "/etc", ".", "", "taxes", "Link", "a.txt", "None"]
)
def test_a_subfolder_that_cannot_be_kept_private_is_refused(home, http, entry):
    home.write("a.txt", "one")
    home.write("Taxes/t.txt", "secret")
    (home.root / "Link").symlink_to(home.root / "Taxes")
    resp = _put(home, http, only_me=[entry])
    assert resp.status_code == 422 and _error(resp) == "invalid_folder"


def test_an_unknown_field_is_refused(home, http):
    assert _put(home, http, owner="someone").status_code == 422


@pytest.mark.parametrize("entry", ["Taxes", "Taxes/2024", "Papers"])
def test_a_subfolder_another_admin_keeps_cannot_be_taken(home, http, entry):
    home.write("Papers/Taxes/2024/t.txt", "secret")
    home.write("Taxes/2024/t.txt", "secret")
    assert _put(home, http, who=home.dora, only_me=["Taxes", "Papers/Taxes"]).status_code == 200
    resp = _put(home, http, only_me=[entry])
    assert resp.status_code == 409 and _error(resp) == "only_me_taken"
    # Leaving it out of the list does not remove it either.
    assert _put(home, http, only_me=[]).status_code == 200
    home.sync()
    assert home.sees(home.ben) == set() and home.sees(home.anna) == set()


@pytest.mark.parametrize("chosen", ["Taxes", "Taxes/2024"])
@pytest.mark.parametrize("sent", ["the mark", "no list"])
def test_a_folder_kept_to_one_person_cannot_become_the_family_folder(home, http, chosen, sent):
    home.write("Taxes/2024/t.txt", "secret")
    mark = str(home.root / "Taxes")
    before = _put(home, http, only_me=["Taxes"]).json()
    marks = [mark] if sent == "the mark" else None
    resp = _put(home, http, path=str(home.root / chosen), only_me=marks)
    assert resp.status_code == 422 and _error(resp) == "invalid_folder"
    after = http.get(URL, headers=_as(home, home.anna)).json()
    assert (after["path"], after["only_me"]) == (before["path"], before["only_me"])
    # Taking the mark away in the same save is a clear choice.
    resp = _put(home, http, path=str(home.root / chosen), only_me=[])
    assert resp.status_code == 200, resp.text


def test_a_save_that_cannot_take_the_gate_saves_nothing(home, http, monkeypatch):
    from services import family_folder

    monkeypatch.setattr(family_folder, "_GATE_TIMEOUT_MS", 200)
    with family_folder.gate():
        resp = _put(home, http)
    assert resp.status_code == 503 and _error(resp) == "family_folder_busy"
    assert family_folder.get_settings() is None


def test_a_save_that_leaves_copies_behind_says_how_many(home, http, monkeypatch):
    home.write("a.txt", "one")
    home.save()
    home.sync()

    def down(*_a, **_k):
        raise ConnectionError("qdrant is down")

    with monkeypatch.context() as m:
        m.setattr(home.vs, "delete_where", down)
        resp = _put(home, http, mode="private")
    assert resp.status_code == 503 and _error(resp) == "family_leave_incomplete"
    assert resp.json()["detail"]["remaining"] == 1
    home.sync()
    assert home.sees(home.ben) == set()


# -- preview ----------------------------------------------------------------


def test_the_preview_counts_without_naming_files_or_another_admins_folder(home, http):
    home.write("a.txt", "one")
    home.write("Photos/b.txt", "two")
    home.write("Photos/2024/c.txt", "three")
    home.write("Dora/d.txt", "secret")
    home.save(home.dora, mode="private", only_me=["Dora"])
    home.sync()

    def preview():
        r = http.get(
            f"{URL}/preview", params={"path": str(home.root)}, headers=_as(home, home.anna)
        )
        assert r.status_code == 200, r.text
        assert "a.txt" not in r.text and "Dora/" not in r.text
        return r.json()

    body = preview()
    assert (body["files"], body["indexed"], body["becomes_visible"]) == (3, 3, 3)
    assert body["subfolders"] == [{"name": "Photos", "files": 2}]
    assert body["duplicates"] == 0 and body["truncated"] is False
    home.save(home.dora)
    home.sync()
    assert preview()["becomes_visible"] == 0


def test_the_preview_stops_counting_in_a_very_large_folder(home, http, monkeypatch):
    from routes import admin_family_folder

    monkeypatch.setattr(admin_family_folder, "PREVIEW_MAX_FILES", 2)
    for i in range(3):
        home.write(f"{i}.txt", str(i))
    r = http.get(f"{URL}/preview", params={"path": str(home.root)}, headers=_as(home, home.anna))
    assert r.json()["truncated"] is True and r.json()["files"] == 2


# -- rescan -----------------------------------------------------------------


def test_rescan_compares_the_folders_once_decided(home, http):
    home.write("a.txt", "one")
    home.save()
    home.clear_jobs()
    assert http.post("/ingest", headers=_as(home, home.ben)).status_code == 403
    first = http.post("/ingest", json={}, headers=_as(home, home.dora)).json()
    assert first["roots"] == [str(home.root)] and first["user_id"] == home.anna
    again = http.post("/ingest", headers=_as(home, home.dora)).json()
    assert again["roots"] == [] and again["already_queued"] == [str(home.root)]
    http.post("/ingest", json={"confirm_removals": True}, headers=_as(home, home.dora))
    assert [j["payload"]["confirm_removals"] for j in home.jobs()] == [False, True]
    assert all(j["payload"]["reread_older"] for j in home.jobs())
    bad = http.post("/ingest", json={"path": "/etc"}, headers=_as(home, home.anna))
    assert bad.status_code == 422


# -- what a person may still do with one document ---------------------------


def _calls(http, headers, doc_id):
    return {
        "unshare": http.delete(f"/api/v1/documents/{doc_id}/publish", headers=headers),
        "unshare file": http.delete(f"/api/v1/files/{doc_id}/publish", headers=headers),
        "delete": http.delete(f"/api/v1/documents/{doc_id}", headers=headers),
    }


def test_a_family_folder_document_leaves_only_with_its_file(home, http):
    home.write("a.txt", "one")
    home.save()
    home.sync()
    doc = home.doc_id(home.anna, "a.txt")
    for name, resp in _calls(http, _as(home, home.anna), doc).items():
        assert (resp.status_code, _error(resp)) == (409, "in_family_folder"), name
    admin = http.delete(f"/api/v1/admin/shared-items/files/{doc}", headers=_as(home, home.dora))
    assert (admin.status_code, _error(admin)) == (409, "in_family_folder")
    assert home.sees(home.ben) == {"a.txt"}


def test_an_only_me_document_cannot_be_shared_by_hand(home, http):
    home.write("Taxes/t.txt", "secret")
    home.save(only_me=["Taxes"])
    home.sync()
    doc = home.doc_id(home.anna, "Taxes/t.txt")
    for url in (f"/api/v1/documents/{doc}/publish", f"/api/v1/files/{doc}/publish"):
        resp = http.post(url, json={"scope": "shared"}, headers=_as(home, home.anna))
        assert (resp.status_code, _error(resp)) == (409, "only_me_folder"), url
    assert _error(_calls(http, _as(home, home.anna), doc)["delete"]) == "in_library_folder"
    assert home.sees(home.ben) == set()


def test_other_documents_are_shared_unshared_and_deleted_as_before(home, http, tmp_path):
    from services.ingest import ingest_file

    outside = (tmp_path / "workspace").resolve() / "note.txt"
    outside.write_text("mine")
    home.save()
    home.sync()
    ingest_file(str(outside), user_id=home.anna)
    row = home.pg.fetch_one("SELECT id FROM file_index WHERE file_path = %s", (str(outside),))
    headers = _as(home, home.anna)
    url = f"/api/v1/files/{row['id']}/publish"
    assert http.post(url, json={"scope": "shared"}, headers=headers).status_code == 200
    assert len(home.found(home.ben)) == 1
    assert http.delete(url, headers=headers).status_code == 204
    assert home.found(home.ben) == {}
    assert http.delete(f"/api/v1/documents/{row['id']}", headers=headers).status_code == 200


def test_the_library_labels_documents_from_the_family_folder(home, http):
    home.write("a.txt", "one")
    home.write("Taxes/t.txt", "secret")
    home.save(only_me=["Taxes"])
    home.sync()

    def labels(who):
        docs = http.get("/api/v1/documents", headers=_as(home, who)).json()
        docs = docs if isinstance(docs, list) else docs["documents"]
        # Other live tests leave shared documents in this database; look only at our two.
        ours = {"a.txt", "t.txt"}
        return {d["display_name"]: d["in_family_folder"] for d in docs if d["display_name"] in ours}

    assert labels(home.anna) == {"a.txt": True, "t.txt": False}
    assert labels(home.ben) == {"a.txt": True}
    doc = home.doc_id(home.anna, "a.txt")
    detail = http.get(f"/api/v1/documents/{doc}", headers=_as(home, home.anna)).json()
    assert detail["in_family_folder"] is True


def test_a_folder_outside_the_library_folders_is_refused(home, http, tmp_path):
    (tmp_path / "other").mkdir()
    resp = _put(home, http, path=str(tmp_path / "other"))
    assert resp.status_code == 422 and _error(resp) == "invalid_folder"


def test_a_held_document_is_no_longer_labelled_and_can_be_deleted(home, http):
    for i in range(12):
        home.write(f"{i}.txt", f"page {i}")
    home.write("a.txt", "one")
    home.save()
    home.sync()
    doc = home.doc_id(home.anna, "3.txt")
    for i in range(12):
        (home.root / f"{i}.txt").unlink()
    home.sync()
    headers = _as(home, home.anna)
    detail = http.get(f"/api/v1/documents/{doc}", headers=headers).json()
    assert detail["in_family_folder"] is False
    assert http.delete(f"/api/v1/documents/{doc}", headers=headers).status_code == 200
    assert "3.txt" not in home.sees(home.anna)


def test_the_preview_counts_copies_that_would_go_from_an_own_folder(home, http):
    from services.ingest import ingest_file

    path = home.write("Mine/x.txt", "mine")
    home.write("a.txt", "one")
    home.save(only_me=["Mine"])
    home.sync()
    ingest_file(str(path), user_id=home.dora)
    r = http.get(f"{URL}/preview", params={"path": str(home.root)}, headers=_as(home, home.anna))
    assert r.json()["duplicates"] == 1


def test_a_replaced_only_me_folder_is_reported_and_can_be_accepted(home, http):
    home.write("Private/p.txt", "secret")
    assert _put(home, http, only_me=["Private"]).status_code == 200
    (home.root / "Private").rename(home.root / "Old")
    home.write("Private/new.txt", "fresh")
    body = _put(home, http, only_me=["Private"]).json()
    assert body["status"]["state"] == "only_me_missing"
    assert [(m["exists"], m["replaced"]) for m in body["only_me"]] == [(False, True)]
    body = _put(home, http, only_me=["Private", "Old"], accept_replaced=True).json()
    assert [(m["exists"], m["replaced"]) for m in body["only_me"]] == [(True, False)] * 2


def test_the_preview_lists_empty_subfolders_but_nothing_of_another_admins(home, http):
    home.write("Dora/Inner/d.txt", "secret")
    home.write("Mine/m.txt", "mine")
    (home.root / "New").mkdir()
    (home.root / "Dora" / "Empty").mkdir()
    (home.root / ".hidden").mkdir()
    (home.root / "Link").symlink_to(home.root / "New")
    home.save(home.dora, mode="private", only_me=["Dora"])
    home.save(mode="private", only_me=["Mine"])

    def preview(path):
        r = http.get(f"{URL}/preview", params={"path": str(path)}, headers=_as(home, home.anna))
        assert r.status_code == 200, r.text
        return {f["name"]: f["files"] for f in r.json()["subfolders"]}

    assert preview(home.root) == {"Mine": 1, "New": 0}
    assert preview(home.root / "Dora") == {}


def test_a_newly_chosen_empty_folder_is_empty_and_not_missing(home, http):
    def state():
        return http.get(URL, headers=_as(home, home.anna)).json()["status"]["state"]

    (home.root / "Fam").mkdir()
    home.write("beside.txt", "mine")
    home.save(path=str(home.root / "Fam"))
    assert state() == "folder_empty"
    home.sync()
    assert state() == "folder_empty"
    home.write("Fam/a.txt", "one")
    home.sync()
    assert state() == "ok"


def test_a_missing_mark_is_named_before_an_empty_folder(home, http):
    (home.root / "Fam").mkdir()
    home.write("Taxes/t.txt", "secret")
    assert _put(home, http, only_me=["Taxes"]).status_code == 200
    home.save(path=str(home.root / "Fam"))
    (home.root / "Taxes").rename(home.root / "Tax")
    body = http.get(URL, headers=_as(home, home.anna)).json()
    assert body["status"]["state"] == "only_me_missing"


def test_a_change_of_folder_with_full_old_marks_keeps_them(home, http):
    home.write("Old/Taxes/t.txt", "secret")
    home.write("New/Diary/d.txt", "secret")
    home.write("New/a.txt", "one")
    assert _put(home, http, path=str(home.root / "Old"), only_me=["Taxes"]).status_code == 200
    # What the page sends: the old mark as a full path, the new one relative.
    old = str(home.root / "Old" / "Taxes")
    resp = _put(home, http, path=str(home.root / "New"), only_me=[old, "Diary"])
    assert resp.status_code == 200, resp.text
    assert {m["path"] for m in resp.json()["only_me"]} == {old, "Diary"}
    # A mode on its own keeps folder and marks.
    body = http.put(URL, json={"mode": "private"}, headers=_as(home, home.anna)).json()
    assert body["path"] == str(home.root / "New")
    assert {m["path"] for m in body["only_me"]} == {old, "Diary"}
    home.sync()
    assert home.sees(home.ben) == set()


def test_a_folder_name_ending_in_a_space_is_another_folder(home, http):
    home.write("Taxes /spaced.txt", "secret")
    home.write("Taxes/plain.txt", "shared")
    resp = _put(home, http, only_me=["Taxes /"])
    assert resp.status_code == 200, resp.text
    assert [m["path"] for m in resp.json()["only_me"]] == ["Taxes "]
    home.sync()
    assert home.sees(home.ben) == {"Taxes/plain.txt"}
    # Both can be kept, and a family folder may end in a space too.
    both = _put(home, http, only_me=["Taxes ", "Taxes"]).json()
    assert [m["path"] for m in both["only_me"]] == ["Taxes", "Taxes "]
    chosen = _put(home, http, path=str(home.root / "Taxes "), only_me=[]).json()
    assert chosen["path"] == str(home.root / "Taxes ")


def test_a_name_of_only_spaces_needs_such_a_folder(home, http):
    resp = _put(home, http, only_me=["  "])
    assert resp.status_code == 422 and _error(resp) == "invalid_folder"
    (home.root / "  ").mkdir()
    assert _put(home, http, only_me=["  "]).status_code == 200
