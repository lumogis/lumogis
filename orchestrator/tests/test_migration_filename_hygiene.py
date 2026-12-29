# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration filename hygiene guard (LUM-590).

The migration runner (:mod:`db_migrations`) tracks applied migrations **by
filename** in ``schema_migrations`` and discovers them by glob + lexical sort.
Two consequences follow, and this test enforces both:

1. **No new duplicate integer prefixes.** Parallel branches that each grab the
   same next number produce colliding files (e.g. ``044-a.sql`` and
   ``044-b.sql``). Lexical order still applies them deterministically, but the
   collision is confusing for operators and a smell. Three such collisions
   already exist in history (024/043/044) and are *grandfathered* here: because
   the runner keys on filename, renaming an already-applied migration would make
   the renamed file re-run on every existing install. Each grandfathered pair
   creates disjoint objects behind idempotent guards, so re-application order is
   irrelevant — but they must not be renumbered. New collisions are rejected.

2. **The next free integer is unambiguous.** ``max(prefix) + 1`` must be unused,
   so a contributor can always compute the next number without ambiguity.

This is a pure-filesystem test — it needs no database and runs in the fast unit
suite.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_MIGRATIONS_DIR = _REPO_ROOT / "postgres" / "migrations"

# Integer prefixes with a known, accepted historical duplicate. Keyed on the
# prefix; the value is the exact set of filenames that share it. Grandfathered
# because they are already applied in the field and the runner tracks by
# filename (renaming would re-trigger them). Do NOT add to this set — resolve
# new collisions by picking the next free integer instead.
_GRANDFATHERED_COLLISIONS: dict[int, set[str]] = {
    24: {
        "024-paperless-external-documents.sql",
        "024-sessions-user-updated-at-index.sql",
    },
    43: {
        "043-biography-conflict-resolutions.sql",
        "043-privacy-mode.sql",
    },
    44: {
        "044-entities-write-isolation.sql",
        "044-user-invites.sql",
    },
}

# Tokens that make a migration safe to re-apply / order-independent. At least
# one must appear in each grandfathered colliding file.
_IDEMPOTENT_GUARD_TOKENS = (
    "IF NOT EXISTS",
    "OR REPLACE",
    "IF EXISTS",
    "ON CONFLICT",
)

_PREFIX_RE = re.compile(r"^(\d+)-")


def _migration_files() -> list[Path]:
    files = sorted(_MIGRATIONS_DIR.glob("*.sql"))
    assert files, f"no migration files found under {_MIGRATIONS_DIR}"
    return files


def _prefix_map() -> dict[int, list[str]]:
    by_prefix: dict[int, list[str]] = defaultdict(list)
    for path in _migration_files():
        m = _PREFIX_RE.match(path.name)
        assert m, f"migration {path.name!r} does not start with an integer prefix"
        by_prefix[int(m.group(1))].append(path.name)
    return by_prefix


def test_every_migration_has_integer_prefix() -> None:
    for path in _migration_files():
        assert _PREFIX_RE.match(path.name), f"{path.name!r} lacks an NNN- integer prefix"


def test_no_unexpected_prefix_collisions() -> None:
    collisions = {
        prefix: sorted(names) for prefix, names in _prefix_map().items() if len(names) > 1
    }
    expected = {prefix: sorted(names) for prefix, names in _GRANDFATHERED_COLLISIONS.items()}
    assert collisions == expected, (
        "migration integer-prefix collisions changed.\n"
        f"  found:       {collisions}\n"
        f"  grandfathered: {expected}\n"
        "Pick the next free integer for a new migration instead of reusing a "
        "prefix; renaming an applied migration re-triggers it (runner keys on "
        "filename). If a historical collision was intentionally resolved, update "
        "_GRANDFATHERED_COLLISIONS."
    )


def test_grandfathered_collisions_are_idempotent() -> None:
    for prefix, names in _GRANDFATHERED_COLLISIONS.items():
        for name in names:
            sql = (_MIGRATIONS_DIR / name).read_text(encoding="utf-8").upper()
            assert any(tok in sql for tok in _IDEMPOTENT_GUARD_TOKENS), (
                f"grandfathered colliding migration {name!r} (prefix {prefix}) has no "
                f"idempotent guard {_IDEMPOTENT_GUARD_TOKENS}; order-independence is "
                "not guaranteed"
            )


def test_next_free_integer_is_unambiguous() -> None:
    by_prefix = _prefix_map()
    next_free = max(by_prefix) + 1
    assert next_free not in by_prefix, (
        f"computed next free migration integer {next_free:03d} is already in use"
    )
    # Guard against silent drift: keep this in step with the highest migration.
    # Bumped to 85 after migration 084-entity-delete-hide (LUM-966 — 'block' name
    # rules, per-member Hide, delete retry tombstones).
    # 84 came after migration 083-entity-merges (LUM-965 — one undo record
    # per entity merge).
    # 83 came after migration 082-entity-name-rules (LUM-967 — per-member
    # name rules written by a kind correction, read by store_entities).
    # 82 came after migration 081-entity-relations-evidence-idx (LUM-952 —
    # the (evidence_id, user_id) index for the co-occurrence aggregate).
    # 81 came after migration 080-entity-edges-reconcile-backoff (LUM-599
    # retry budget + LUM-600 partial index for the typed-edge reconcile scan).
    # 80 came after migration 079-connector-enabled-and-configured-keys
    # (LUM-834 chunk B — a per-user on/off flag that does NOT delete the
    # credential, plus a nullable key-name column so the connectors card can
    # say which fields are set without decrypting anything); 078-email-body
    # -digits landed the 79 step, 077-email-bounce the 78, 076-email-signature
    # the 77 and 075-email-body-text-stripped the 76.
    # 086-web-chat-saved (LUM-994) landed the 87 step. 087/088 are LUM-970's (in flight
    # on agent/lum-970); 089-web-messages-cut-off (LUM-1015) lands the 90 step. Until that
    # branch merges, 087/088 are absent here, which is harmless: the runner applies every
    # unapplied file in sorted order and this ratchet is max + 1.
    # 085-instance-setup (LUM-981) landed the 86 step, 086-web-chat-saved (LUM-994)
    # the 87 one, 087-data-folder-marks (LUM-970) the 88 one and
    # 088-integrity-report (LUM-970 Pass 2) the 89 one.
    # 090-file-index-ingest-version (LUM-972) lands the 91 step.
    # 091-chat-attachments (LUM-1017) lands the 92 step.
    # 092-member-instructions (LUM-1018) lands the 93 step.
    # 093-web-messages-thinking-steps (LUM-1013) lands the 94 step.
    # 094-web-messages-tree (LUM-1014) lands the 95 step.
    # 095-web-message-ratings (LUM-1047) lands the 96 step.
    # 096-capture-chat-recall (LUM-977) lands the 97 step.
    # 097-capture-pin-and-ticks (LUM-977) lands the 98 step.
    # 098-capture-learn (LUM-977 step 4) landed the 99 step.
    # 100 came after migration 099-web-messages-route (LUM-878).
    # 100-entity-graph-prune-pending (LUM-968) landed the 101 step.
    # 101-chat-attachments-library (LUM-1030) landed the 102 step.
    # 103-web-chat-search-trgm (LUM-1049) landed the 104 step.
    # 102-web-messages-entity-refs (LUM-1037) fills the 102 gap; the next free stays 104.
    # 104-projects (LUM-1040) lands the 105 step.
    # 105-privacy-levels (LUM-1092) lands the 106 step.
    # 106-capture-links (LUM-1102) lands the 107 step.
    # 107-house-speakers (LUM-907) landed the 108 step.
    # 108-speaker-handoff-removed (LUM-1120) lands the 109 step.
    # 109-member-erasures (LUM-188) lands the 110 step.
    # 111-external-documents-missing-since (LUM-733) lands the 112 step. 106 to 110 belong
    # to branches in flight when it was numbered.
    # 113-entity-edges-evidence-key (LUM-1131) lands the 114 step; 106 to 112 belong to
    # branches that were open at the same time.
    # 114-calendar-events (LUM-1132) lands the 115 step. 106 to 113 belong to branches that
    # were open at the time; as with 087/088 above, a gap is harmless.
    # 110-signals-sender-hidden (LUM-824) lands the 111 step. 106-109 are taken by branches
    # that have not merged yet.
    # 112-family-folder (LUM-891) lands the 113 step. 106 to 111 belong to branches that
    # are not merged yet; the runner applies every unapplied file by name.
    # 115-speaker-identity (LUM-1111) lands the 116 step; 109 belongs to open work.
    # 111-external-documents-missing-since (LUM-733) landed the 112 step.
    # 116-cleaned-privacy-level (LUM-1125) lands the 117 step. The numbers missing below it
    # belong to branches in flight when it was numbered.
    # 117-cleaned-answers (LUM-1126) lands the 118 step.
    # 118-external-documents-removed-and-kept (LUM-733) lands the 119 step.
    # 119-email-cleanup-asks-first lands the 120 step.
    # 120-family-folder-number (LUM-1150) lands the 121 step.
    # 121-email-categories (LUM-1146) lands the 122 step.
    # 122-email-sort-steps (LUM-1147) lands the 123 step.
    # 123-email-label-ideas (LUM-1145) lands the 124 step.
    # 124-purged-documents-finish (LUM-1170) lands the 125 step.
    # 125-signal-reply-to (LUM-1177) lands the 126 step.
    # 126-duplicate-questions-once (LUM-1181) lands the 127 step.
    # 127-purged-documents-file-state (LUM-1189) lands the 128 step.
    # 128-mail-names-in-library lands the 129 step.
    # 130-reminders (LUM-1143) lands the 131 step; 129 belongs to a branch in flight.
    # 131-unread-files (LUM-1158) lands the 132 step.
    # 137-source-at-home (LUM-1204) lands the 138 step; 132 to 136 belong to branches in flight.
    # 138-chat-archive (LUM-1207) lands the 139 step.
    # 139-browser-searches (LUM-1211) lands the 140 step.
    # 140-chat-proposals (LUM-1212) and 142-entity-map-places (LUM-1184) land the 143 step;
    # 141 belongs to a branch in flight.
    # 148-facts (LUM-1222) lands the 149 step; 143 to 147 belong to branches in flight.
    assert next_free == 149, (
        f"next free migration integer is {next_free:03d}; update this assertion "
        "when adding migrations so the expected next number stays documented"
    )
