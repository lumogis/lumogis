# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — the storage helpers lifted out of ``POST /ingest/upload``."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from starlette.datastructures import UploadFile

import config
from services import upload_storage


@pytest.fixture
def uploads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "uploads"
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(root))
    return root


def _upload(data: bytes, name: str = "a.txt") -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


def test_sanitize_upload_basename_when_path_traversal_then_leaf_only() -> None:
    assert upload_storage.sanitize_upload_basename("../../x.pdf") == "x.pdf"


@pytest.mark.parametrize("name", [None, "", "  ", ".", ".."])
def test_sanitize_upload_basename_when_no_usable_name_then_upload(name) -> None:
    assert upload_storage.sanitize_upload_basename(name) == "upload"


def test_stored_upload_path_when_user_id_has_slash_then_refused(uploads: Path) -> None:
    with pytest.raises(ValueError):
        upload_storage.stored_upload_path(user_id="a/b", file_id="f1", basename="x.txt")


def test_stored_upload_path_when_valid_then_under_member_folder(uploads: Path) -> None:
    path = upload_storage.stored_upload_path(user_id="alice", file_id="f1", basename="x.txt")
    assert path == (uploads / "alice" / "f1_x.txt").resolve()


async def test_stream_to_path_when_within_cap_then_writes_bytes_and_returns_count(
    uploads: Path, tmp_path: Path
) -> None:
    dest = tmp_path / "out.bin"
    total = await upload_storage.stream_to_path(
        _upload(b"hello world"), dest, max_bytes=100, chunk_bytes=4
    )
    assert total == 11
    assert dest.read_bytes() == b"hello world"


async def test_stream_to_path_when_over_cap_then_raises_and_leaves_no_file(
    tmp_path: Path,
) -> None:
    dest = tmp_path / "out.bin"
    with pytest.raises(upload_storage.UploadTooLarge):
        await upload_storage.stream_to_path(_upload(b"123456789"), dest, max_bytes=5, chunk_bytes=4)
    assert not dest.exists()


async def test_stream_to_path_when_exactly_at_cap_then_accepted(tmp_path: Path) -> None:
    dest = tmp_path / "out.bin"
    assert await upload_storage.stream_to_path(_upload(b"12345"), dest, max_bytes=5) == 5


async def test_stream_to_path_when_read_fails_then_file_removed_and_error_reraised(
    tmp_path: Path,
) -> None:
    class _Broken:
        filename = "a.txt"

        async def read(self, n: int) -> bytes:
            raise OSError(28, "No space left on device")

    dest = tmp_path / "out.bin"
    with pytest.raises(OSError) as ei:
        await upload_storage.stream_to_path(_Broken(), dest, max_bytes=100)  # type: ignore[arg-type]
    assert ei.value.errno == 28
    assert not dest.exists()


def test_is_under_member_uploads_when_own_folder_then_true(uploads: Path) -> None:
    p = upload_storage.stored_upload_path(user_id="alice", file_id="f1", basename="x.txt")
    assert upload_storage.is_under_member_uploads(p, "alice") is True
    assert upload_storage.is_under_member_uploads(str(p), "alice") is True


def test_is_under_member_uploads_when_other_members_folder_then_false(uploads: Path) -> None:
    p = upload_storage.stored_upload_path(user_id="alice", file_id="f1", basename="x.txt")
    assert upload_storage.is_under_member_uploads(p, "bob") is False


def test_is_under_member_uploads_when_dotdot_escape_then_false(uploads: Path) -> None:
    config.get_uploads_path()
    sneaky = uploads / "alice" / ".." / "bob" / "f1_x.txt"
    assert upload_storage.is_under_member_uploads(sneaky, "alice") is False
    assert upload_storage.is_under_member_uploads(uploads / "alice" / ".." / "x", "alice") is False


def test_is_under_member_uploads_when_outside_uploads_or_bad_input_then_false(
    uploads: Path, tmp_path: Path
) -> None:
    assert upload_storage.is_under_member_uploads(tmp_path / "x.txt", "alice") is False
    assert upload_storage.is_under_member_uploads("/etc/passwd", "alice") is False
    assert upload_storage.is_under_member_uploads(uploads / "alice", "alice") is False
    assert upload_storage.is_under_member_uploads(uploads / "alice" / "f", "../alice") is False
    assert upload_storage.is_under_member_uploads(uploads / "alice" / "f", "") is False
    assert upload_storage.is_under_member_uploads("", "alice") is False


def test_is_under_member_uploads_when_symlink_escapes_then_false(
    uploads: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    folder = uploads / "alice"
    folder.mkdir(parents=True)
    link = folder / "f1_link.txt"
    link.symlink_to(outside)
    assert upload_storage.is_under_member_uploads(link, "alice") is False
