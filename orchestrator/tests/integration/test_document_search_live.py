# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One search on a real Postgres and Qdrant (LUM-173).

Only Postgres can prove the name SQL (its regular expressions, ``ILIKE`` escaping and the
ranking before the limit), the project set and the isolation between two members; only
Qdrant the ``match any`` path filter nested beside visibility. The embedder is a stub with
one fixed vector, so every chunk scores above the threshold; nothing here asserts relevance.

Skips without a backend on a laptop; fails under ``scripts/test-env.sh run --tier 2``.
"""

# ruff: noqa: E501, F811  (SQL literals; fixtures imported by name)

from __future__ import annotations

import json
import os
import statistics
import time
import unicodedata
import uuid

import pytest
from auth import UserContext
from fastapi.testclient import TestClient
from services.asked_documents import find_asked
from services.document_names import find_by_name
from services.document_names import name_spans
from services.document_names import name_words
from services.document_scope import visible_rows
from services.document_search import search_documents
from tests.integration._pgguard import require_postgres
from tests.integration.test_chat_saved_live import ms  # noqa: F401  (fixture)

import config
from services import documents
from services import projects

DIM = 768
_HEX = "0123456789abcdef0123456789abcdef"


class _Embedder:
    vector_size = DIM

    def ping(self) -> bool:
        return True

    def embed(self, text):
        return [1.0] + [0.0] * (DIM - 1)


@pytest.fixture
def qdrant(monkeypatch):
    from adapters.qdrant_store import QdrantStore

    try:
        vs = QdrantStore(url=os.environ.get("QDRANT_URL", "http://qdrant:6333"))
        vs.create_collection("documents", DIM)
        for key in ("scope", "user_id", "file_path"):
            vs.ensure_payload_index("documents", key)
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Qdrant")
        return None
    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setitem(config._instances, "embedder", _Embedder())
    monkeypatch.setitem(config._instances, "reranker", None)
    return vs


class House:
    """Two members with their own documents, projects and chats; removed afterwards."""

    def __init__(self, pg, vs):
        self.pg, self.vs = pg, vs
        tag = uuid.uuid4().hex[:8]
        self.anna, self.ben = f"anna-{tag}", f"ben-{tag}"
        self.root = f"/lum173/{tag}"
        self.points: list[str] = []

    def ctx(self, uid: str) -> UserContext:
        return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=True)

    def doc(
        self,
        owner,
        name,
        *,
        texts=(),
        scope="personal",
        published_from=None,
        path=None,
        display_name=None,
        age_s=0,
    ) -> tuple[int, str]:
        path = path or f"{self.root}/{owner}/{_HEX}_{name}"
        row = self.pg.fetch_one(
            "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope, "
            "published_from, display_name, updated_at) VALUES (%s, 'h', 'pdf', %s, %s, %s, %s, %s, "
            "now() - make_interval(secs => %s)) RETURNING id",
            (path, len(texts), owner, scope, published_from, display_name, age_s),
        )
        for i, text in enumerate(texts):
            self.chunk(owner, path, text, scope=scope, index=i)
        return int(row["id"]), path

    def chunk(self, owner, path, text, *, scope="personal", index=0):
        pid = str(uuid.uuid4())
        self.points.append(pid)
        self.vs.upsert(
            collection="documents",
            id=pid,
            vector=[1.0] + [0.0] * (DIM - 1),
            payload={
                "file_path": path,
                "user_id": owner,
                "scope": scope,
                "text": text,
                "chunk_index": index,
            },
        )

    def project(self, owner, name, *, scope="personal") -> str:
        pid = str(uuid.uuid4())
        self.pg.execute(
            "INSERT INTO projects (project_id, user_id, name, scope) VALUES (%s::uuid, %s, %s, %s)",
            (pid, owner, name, scope),
        )
        return pid

    def project_file(self, owner, project_id, document_id):
        self.pg.execute(
            "INSERT INTO chat_attachments (id, user_id, project_id, original_filename, stored_suffix, "
            "mime_type, kind, size_bytes, status, source, document_id) VALUES (%s::uuid, %s, %s::uuid, "
            "'f', '.pdf', 'application/pdf', 'document', 0, 'ready', 'library', %s)",
            (str(uuid.uuid4()), owner, project_id, document_id),
        )

    def chat_file(self, owner, project_id, *, path=None, document_id=None, removed=False):
        cid = str(uuid.uuid4())
        self.pg.execute(
            "INSERT INTO web_conversations (conversation_id, user_id, title, project_id) "
            "VALUES (%s::uuid, %s, 't', %s)",
            (cid, owner, project_id),
        )
        self.pg.execute(
            "INSERT INTO chat_attachments (id, user_id, conversation_id, stored_path, original_filename, "
            "stored_suffix, mime_type, kind, size_bytes, status, source, document_id, "
            "removed_from_library) VALUES (%s::uuid, %s, %s::uuid, %s, 'f', '.pdf', "
            "'application/pdf', 'document', %s, 'ready', %s, %s, %s)",
            (
                str(uuid.uuid4()),
                owner,
                cid,
                path,
                0 if document_id else 1,
                "library" if document_id else "upload",
                document_id,
                removed,
            ),
        )

    def search(self, who, q, **kw):
        kw.setdefault("limit", 10)
        return search_documents(self.ctx(who), q, **kw)

    def cleanup(self):
        both = [self.anna, self.ben]
        for table in ("chat_attachments", "web_conversations", "projects"):
            self.pg.execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", (both,))
        self.pg.execute("DELETE FROM file_index WHERE user_id = ANY(%s)", (both,))
        if self.points:
            self.vs._client.delete(collection_name="documents", points_selector=self.points)


@pytest.fixture
def house(ms, qdrant, monkeypatch):
    h = House(ms, qdrant)
    # Uploads are <uploads>/<user_id>/<storage id>_<name>, as on an install.
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", h.root)
    yield h
    h.cleanup()


def _names(response):
    return [h.display_name for h in response.hits]


# ── names: the SQL and name_spans agree ──────────────────────────────────────

_TABLE = [
    "CV.pdf",
    "Thomas_CV_2026.pdf",
    "ThomasCV.pdf",
    "cv2026.docx",
    "McVeigh.pdf",
    "report[final]{v2}(x)+y&z.pdf",
    "50% off.pdf",
    "500 off.pdf",
    "back\\slash.pdf",
    "Lebenslauf CV; 'Anna'.pdf",
    "ThomasCV2026.pdf",
    "x’cv’y.pdf",
    "x„cv“y.pdf",
    "R&D.pdf",
]


@pytest.mark.parametrize(
    "q",
    [
        "cv",
        "CV",
        "50%",
        "final v2",
        "thomas cv",
        "report final",
        "slash",
        "off",
        "mcveigh",
        "anna",
        "pdf",
        "26",
        "R&D.pdf",
    ],
)
def test_name_sql_and_spans_agree_on_the_same_names(house, q):
    for name in _TABLE:
        house.doc(house.anna, name)
    words = name_words(q)
    got = find_by_name(house.ctx(house.anna), words, limit=100)
    ours = [h for h in got if h.file_path.startswith(house.root)]

    def marked(name, word):
        return bool(name_spans(name, [word]))

    all_match = {n for n in _TABLE if all(marked(n, w) for w in words)}
    assert {h.file_path.split("_", 1)[1] for h in ours if h.all_words} == all_match


def test_short_words_match_only_at_a_word_edge(house):
    for name in _TABLE:
        house.doc(house.anna, name)
    got = {
        h.file_path.split("_", 1)[1]
        for h in find_by_name(house.ctx(house.anna), ["cv"], limit=100)
        if h.file_path.startswith(house.root)
    }
    assert got == {
        "CV.pdf",
        "Thomas_CV_2026.pdf",
        "ThomasCV.pdf",
        "cv2026.docx",
        "Lebenslauf CV; 'Anna'.pdf",
        "ThomasCV2026.pdf",
        "x’cv’y.pdf",
        "x„cv“y.pdf",
    }


def test_like_wildcards_and_storage_ids_and_folders_never_match(house):
    house.doc(house.anna, "50% off.pdf")
    house.doc(house.anna, "500 off.pdf")
    house.doc(house.anna, "x.pdf")
    house.doc(house.anna, "letter.pdf", path=f"{house.root}/zzfolder/letter.pdf")
    ctx = house.ctx(house.anna)

    def names(words):
        return [
            h.file_path.rsplit("/", 1)[1]
            for h in find_by_name(ctx, words, limit=100)
            if h.file_path.startswith(house.root) and h.all_words
        ]

    assert names(["50%"]) == [f"{_HEX}_50% off.pdf"]
    assert names(["abcdef"]) == []  # inside the storage id of every upload here
    assert names(["zzfolder"]) == []


def test_display_name_is_what_matches_for_an_external_document(house):
    house.doc(
        house.anna,
        "42",
        path=f"paperless://{house.anna}/documents/42",
        display_name="Rent contract",
    )
    assert _names(house.search(house.anna, "rent")) == ["Rent contract"]


@pytest.mark.parametrize(("stored", "asked"), [("NFD", "NFC"), ("NFC", "NFD")])
def test_a_name_matches_however_its_accents_are_composed(house, stored, asked):
    house.doc(house.anna, unicodedata.normalize(stored, "Müller.pdf"))
    (hit,) = house.search(house.anna, unicodedata.normalize(asked, "Müller")).hits
    assert hit.display_name == unicodedata.normalize("NFC", "Müller.pdf")
    assert [(s.start, s.end) for s in hit.name_highlights] == [(0, 6)]


def test_an_older_full_match_is_not_pushed_out_by_newer_ones(house):
    house.doc(house.anna, "CV.pdf", age_s=10_000)
    for i in range(6):
        house.doc(house.anna, f"cv2026-{i}.pdf")
    got = find_by_name(house.ctx(house.anna), ["cv"], limit=5, ids=None)
    assert got[0].file_path.endswith("_CV.pdf")


def test_one_whole_word_is_enough_and_ranks_after_both_words(house):
    house.doc(house.anna, "CV.pdf")
    house.doc(house.anna, "job CV.pdf", age_s=10_000)
    assert _names(house.search(house.anna, "job CV"))[:2] == ["job CV.pdf", "CV.pdf"]


# ── name and content together ────────────────────────────────────────────────


def test_the_file_is_first_when_many_others_match_by_content(house):
    for i in range(45):
        house.doc(house.anna, f"other-{i}.pdf", texts=[f"my cv note {i}"])
    cv, _ = house.doc(house.anna, "CV.pdf")

    out = house.search(house.anna, "cv")
    assert out.hits[0].document_id == cv and out.hits[0].matched_in == ["name"]
    assert len(out.hits) == 10 and not out.degraded
    content = out.hits[1]
    assert content.matched_in == ["content"] and content.excerpt and content.highlights


# ── projects ─────────────────────────────────────────────────────────────────


def test_a_projects_documents_are_its_files_and_the_members_own_chat_files(house):
    a = house.anna
    pid = house.project(a, "Job hunt")
    filed, _ = house.doc(a, "cover letter.pdf", texts=["job application letter"])
    house.project_file(a, pid, filed)
    uploaded, up_path = house.doc(a, "CV.pdf", texts=["job history of the applicant"])
    house.chat_file(a, pid, path=up_path)
    picked, _ = house.doc(a, "references.pdf", texts=["job references"])
    house.chat_file(a, pid, document_id=picked)
    outside, out_path = house.doc(a, "job outside.pdf", texts=["job elsewhere"])
    house.chat_file(a, None, path=out_path)
    gone, gone_path = house.doc(a, "job removed.pdf", texts=["job removed"])
    house.chat_file(a, pid, path=gone_path, removed=True)

    assert projects.document_ids(house.ctx(a), pid) == {filed, uploaded, picked}
    out = house.search(a, "job", project_id=pid)
    assert {h.document_id for h in out.hits} == {filed, uploaded, picked}
    assert all([r.name for r in h.projects] == ["Job hunt"] for h in out.hits)
    every = house.search(a, "job")
    assert {h.document_id for h in every.hits} == {filed, uploaded, picked, outside, gone}
    by_id = {h.document_id: [r.project_id for r in h.projects] for h in every.hits}
    assert by_id[uploaded] == [pid] and by_id[outside] == [] and by_id[gone] == []


def test_a_project_with_no_files_finds_nothing(house):
    house.doc(house.anna, "CV.pdf", texts=["cv"])
    pid = house.project(house.anna, "Empty")
    assert house.search(house.anna, "cv", project_id=pid).hits == []


# ── two members ──────────────────────────────────────────────────────────────


def test_another_member_never_gets_a_personal_document(house):
    a, b = house.anna, house.ben
    pid = house.project(a, "Secret plans", scope="shared")
    doc, path = house.doc(a, "salary.pdf", texts=["salary numbers"])
    house.project_file(a, pid, doc)
    house.chat_file(a, pid, path=path)

    assert house.search(b, "salary").hits == []  # by name and by content
    assert house.search(b, "salary", project_id=pid).hits == []
    assert find_by_name(house.ctx(b), ["salary"], limit=10) == []
    # Ben has his own file at the path of Anna's chat upload: her chat must not label it.
    mine, _ = house.doc(b, "salary.pdf", path=path, texts=["ben salary"])
    row = visible_rows(house.ctx(b), [mine])[mine]
    house.pg.execute("UPDATE projects SET scope = 'shared' WHERE project_id = %s::uuid", (pid,))
    assert projects.projects_of_documents(house.ctx(b), [row]) == {}
    (hit,) = house.search(b, "salary").hits
    assert hit.document_id == mine and hit.projects == []


def test_a_shared_project_gives_only_what_the_reader_can_open(house):
    a, b = house.anna, house.ben
    pid = house.project(a, "Household", scope="shared")
    unshared, _ = house.doc(a, "plan unshared.pdf", texts=["plan private"])
    house.project_file(a, pid, unshared)
    _, chat_path = house.doc(a, "plan chat.pdf", texts=["plan from my chat"])
    house.chat_file(a, pid, path=chat_path)

    assert projects.document_ids(house.ctx(b), pid) == set()
    assert house.search(b, "plan", project_id=pid).hits == []

    shared_path = f"{house.root}/shared/plan unshared.pdf"
    copy, _ = house.doc(
        a, "x", scope="shared", published_from=unshared, path=shared_path, texts=["plan private"]
    )
    (hit,) = house.search(b, "plan", project_id=pid).hits
    assert hit.document_id == copy and hit.is_owner is False
    assert [r.name for r in hit.projects] == ["Household"]
    # A household document Anna attached in her own chat of the project stays out of it.
    notes, _ = house.doc(a, "plan notes.pdf", texts=["plan notes"])
    notes_copy, _ = house.doc(
        a, "x", scope="shared", published_from=notes, path=f"{house.root}/shared/plan notes.pdf"
    )
    house.chat_file(a, pid, document_id=notes)
    assert projects.document_ids(house.ctx(b), pid) == {copy}
    by_id = {h.document_id: h.projects for h in house.search(b, "plan").hits}
    assert by_id[notes_copy] == []
    # The owner sees it once, as their own row.
    own = [h.document_id for h in house.search(a, "plan").hits]
    assert unshared in own and copy not in own and len(own) == len(set(own))


def test_a_label_names_only_a_project_the_reader_can_see(house):
    a, b = house.anna, house.ben
    private = house.project(a, "Anna only")
    source, _ = house.doc(a, "menu.pdf")
    copy, _ = house.doc(
        a, "x", scope="shared", published_from=source, path=f"{house.root}/s/menu.pdf"
    )
    house.project_file(a, private, source)
    # Ben's own chat still points at the project, which Anna no longer shares.
    _, mine = house.doc(b, "menu notes.pdf")
    house.chat_file(b, private, path=mine)

    hits = house.search(b, "menu").hits
    assert len(hits) == 2 and {copy} < {h.document_id for h in hits}
    assert [h.projects for h in hits] == [[], []]
    assert [r.name for r in house.search(a, "menu").hits[0].projects] == ["Anna only"]


def test_the_owners_shared_copy_is_shown_as_their_own_document(house):
    a = house.anna
    source, path = house.doc(a, "budget.pdf")
    house.doc(a, "x", scope="shared", published_from=source, path=path + ".copy", texts=["money"])
    (hit,) = house.search(a, "money").hits
    assert hit.document_id == source and hit.scope == "personal"


def test_the_owner_narrowing_to_shared_still_finds_their_own_shared_file(house):
    a = house.anna
    source, _ = house.doc(a, "boiler manual.pdf")
    copy, _ = house.doc(
        a, "x", scope="shared", published_from=source, path=f"{house.root}/s/boiler manual.pdf"
    )
    got = find_by_name(house.ctx(a), ["boiler"], limit=10, scope_filter="shared")
    assert copy in [h.id for h in got]
    assert [h.id for h in find_by_name(house.ctx(a), ["boiler"], limit=10)] == [source]


def test_a_project_the_member_cannot_see_is_not_found(house):
    pid = house.project(house.anna, "Private")
    for bad in (pid, str(uuid.uuid4()), "not-a-uuid"):
        with pytest.raises(projects.ProjectNotFound):
            house.search(house.ben, "cv", project_id=bad)


def test_a_chunk_without_a_visible_row_is_dropped(house):
    house.chunk(house.anna, f"{house.root}/gone.pdf", "orphaned words")
    assert house.search(house.anna, "orphaned").hits == []


# ── the chat tool, the entry search, the Library ─────────────────────────────


def test_search_files_gives_the_named_file_first_with_its_opening_text(house):
    from services.tools import _search_files

    for i in range(6):
        house.doc(house.anna, f"other-{i}.pdf", texts=["Thomas applied for the job"])
    house.doc(house.anna, "Thomas CV.pdf", texts=["Curriculum vitae", "Ten years as an engineer"])
    out = json.loads(_search_files({"query": "Thomas CV"}, user_id=house.anna))
    first = out["results"][0]
    assert first["matched"] == "name" and first["path"].endswith("_Thomas CV.pdf")
    for text in ("File name: Thomas CV.pdf", "Curriculum vitae", "Ten years as an engineer"):
        assert text in first["text"]
    assert out["count"] == len(out["results"]) and out["count"] > 1


def test_an_entry_is_found_by_its_other_names(ms, monkeypatch):
    import main

    tag = uuid.uuid4().hex[:8]
    ids = []
    for name, aliases, mentions in (
        (f"Robert {tag}", [f"Bobby{tag}"], 1),
        (f"Bobby{tag} Junior", [], 9),
    ):
        row = ms.fetch_one(
            "INSERT INTO entities (name, entity_type, aliases, user_id, mention_count) "
            "VALUES (%s, 'PERSON', %s, 'default', %s) RETURNING entity_id::text AS id",
            (name, aliases, mentions),
        )
        ids.append(row["id"])
    try:
        client = TestClient(main.app)

        def found(q):
            body = client.get("/api/v1/kg/search", params={"q": q}).json()
            return [e["entity_id"] for e in body["entities"]]

        # The exact other name first, although the other entry is mentioned more.
        assert found(f"bobby{tag}") == ids
        assert found(f"%{tag}") == [] and found(f"Bobby_{tag}") == []
    finally:
        ms.execute("DELETE FROM entities WHERE entity_id = ANY(%s::uuid[])", (ids,))


def test_the_library_pages_and_filters_on_the_server(house):
    a = house.anna
    ids = [house.doc(a, f"page {i:02d}.pdf", age_s=i // 3)[0] for i in range(60)]
    house.doc(a, "x", scope="shared", published_from=ids[55], path=f"{house.root}/s55")
    ctx = house.ctx(a)

    def mine(rows):
        return [r.document_id for r in rows if r.document_id in ids]

    first, more = documents.list_document_page(ctx, limit=30, q="page")
    second, last = documents.list_document_page(ctx, limit=30, offset=30, q="page")
    seen = mine(first) + mine(second)
    assert more is True and last is False
    assert len(seen) == 60 and len(set(seen)) == 60
    shared, has_more = documents.list_document_page(ctx, limit=30, q="page", shared_only=True)
    assert mine(shared) == [ids[55]] and has_more is False


def test_timing_of_a_name_search_at_ten_thousand_documents(house, ms):
    ms.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id) "
        "SELECT %s || '/bulk/invoice_' || g || '.pdf', 'h', 'pdf', %s FROM generate_series(1, 10000) g",
        (house.root, house.anna),
    )
    took = []
    for _ in range(5):
        start = time.perf_counter()
        find_by_name(house.ctx(house.anna), ["invoice", "99"], limit=10)
        took.append((time.perf_counter() - start) * 1000)
    print(f"\nname search over 10,000 documents: median {statistics.median(took):.0f} ms")


# ── a file asked for by name in chat ─────────────────────────────────────────


def test_find_my_cv_is_the_callers_own_and_never_a_members_private_one(house):
    _, mine = house.doc(house.anna, "ThomasCV2026.pdf", texts=("Baker since 2016.",))
    house.doc(house.ben, "BenCV.pdf", texts=("Ben's private history.",))

    def found():
        return find_asked("find my CV", house.anna, max_tokens=900)

    assert [(d.doc.file_path, d.text) for d in found()] == [(mine, "Baker since 2016.")]

    source, path = house.doc(house.ben, "Household CV.pdf", texts=("Ben, shared.",))
    house.doc(
        house.ben,
        "Household CV.pdf",
        texts=("Ben, shared.",),
        scope="shared",
        path=path,
        published_from=source,
    )
    assert [d.doc.file_path for d in found()] == [mine, path]
    assert found()[1].doc.scope == "shared"

    # The caller's own shared copy is the same document as the source: listed once.
    source = house.pg.fetch_one("SELECT id FROM file_index WHERE file_path = %s", (mine,))["id"]
    house.doc(
        house.anna,
        "ThomasCV2026.pdf",
        texts=("Baker since 2016.",),
        scope="shared",
        path=mine,
        published_from=source,
    )
    assert [d.doc.file_path for d in found()] == [mine, path]
