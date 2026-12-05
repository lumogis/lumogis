# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Data check: a stored report of where disk, Postgres and Qdrant disagree (LUM-970).

``checks`` produces findings, ``store`` keeps them, ``runner`` runs one check at a
time under a Postgres advisory lock, ``actions`` applies the per-item operations an
admin confirms. Nothing in this package deletes a file.
"""

from __future__ import annotations

KINDS: tuple[str, ...] = (
    "file_untracked",
    "file_missing",
    "document_no_vectors",
    "vectors_orphaned",
    "checksum_mismatch",
)


def run_scheduled() -> None:
    from services.integrity import runner

    runner.run_scheduled()


def start_run(*args, **kwargs) -> int:
    from services.integrity import runner

    return runner.start_run(*args, **kwargs)


__all__ = ["KINDS", "run_scheduled", "start_run"]
