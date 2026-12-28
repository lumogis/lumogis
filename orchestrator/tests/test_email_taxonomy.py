# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for services/email_taxonomy.py (LUM-629).

Covers the sparse-overlay store, the deterministic matcher, validation, the
per-label reclassify (keep-current on no-match), and the disable/delete sweep.
Uses a functional in-memory fake MetadataStore that understands the specific
queries the service issues (the real Postgres path is exercised in CI compose).
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from models.email_taxonomy import CategoryPatchItem
from models.email_taxonomy import RuleItem
from models.email_taxonomy import RuleMatch
from models.email_taxonomy import TaxonomyPatch

import config
from services import email_taxonomy as et


class FakeStore:
    """In-memory store keyed by (user_id, slug) / (user_id, rule_id) + signals."""

    def __init__(self):
        self.tax: dict[tuple[str, str], dict] = {}
        self.rules: dict[tuple[str, str], dict] = {}
        self.signals: list[dict] = []
        self.imap_sources: set[tuple[str, str]] = set()
        self.fail_next_sweep = False
        self._in_txn = False
        self._txn_snapshot = None

    # -- helpers -------------------------------------------------------------
    def add_signal(self, user_id, signal_id, source_id, title, category, imap=True, extra=()):
        self.signals.append(
            {
                "signal_id": signal_id,
                "user_id": user_id,
                "source_id": source_id,
                "title": title,
                "category": category,
                "extra_labels": list(extra),
            }
        )
        if imap:
            self.imap_sources.add((user_id, source_id))

    def _is_imap(self, row):
        return (row["user_id"], row["source_id"]) in self.imap_sources

    # -- MetadataStore surface ----------------------------------------------
    def ping(self) -> bool:
        return True

    def close(self) -> None:
        pass

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        return None

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        q = query.lower()
        p = params or ()
        if "from email_category_taxonomy" in q:
            uid = p[0]
            return [{"slug": s, **v} for (u, s), v in self.tax.items() if u == uid]
        if "from email_classification_rule" in q:
            uid = p[0]
            rows = [{"rule_id": rid, **v} for (u, rid), v in self.rules.items() if u == uid]
            rows.sort(key=lambda r: (r["priority"], r["rule_id"]))
            return rows
        if "from signals" in q:
            uid, slug = p[0], p[1]
            return [
                {"signal_id": r["signal_id"], "title": r["title"]}
                for r in self.signals
                if r["user_id"] == uid and r["category"] == slug and self._is_imap(r)
            ]
        return []

    def execute(self, query: str, params: tuple | None = None) -> None:
        q = query.lower()
        p = params or ()
        if "insert into email_category_taxonomy" in q:
            uid, slug, label, enabled, sort, parent, hint = p
            self.tax[(uid, slug)] = {
                "label": label,
                "enabled": enabled,
                "sort": sort,
                "parent": parent,
                "hint": hint,
            }
        elif "delete from email_category_taxonomy" in q:
            self.tax.pop((p[0], p[1]), None)
        elif "insert into email_classification_rule" in q:
            uid, rid, prio, match, cat, en = p
            import json

            self.rules[(uid, rid)] = {
                "priority": prio,
                "match": json.loads(match) if isinstance(match, str) else match,
                "category": cat,
                "enabled": en,
            }
        elif "delete from email_classification_rule" in q:
            uid = p[0]
            for k in [k for k in self.rules if k[0] == uid]:
                del self.rules[k]
        elif "update email_category_taxonomy set parent" in q:
            parent, uid, old = p
            for (u, _slug), v in self.tax.items():
                if u == uid and v.get("parent") == old:
                    v["parent"] = parent
        elif "update signals set extra_labels" in q:
            slug, uid = p[0], p[1]
            for r in self.signals:
                if r["user_id"] == uid and slug in r["extra_labels"] and self._is_imap(r):
                    r["extra_labels"] = [x for x in r["extra_labels"] if x != slug]
        elif "update signals set category = %s" in q and "and category = %s" in q:
            if self.fail_next_sweep:
                raise RuntimeError("simulated sweep failure")
            target, uid, slug = p[0], p[1], p[2]
            for r in self.signals:
                if r["user_id"] == uid and r["category"] == slug and self._is_imap(r):
                    r["category"] = target
        elif "update signals set category = %s" in q:
            target, uid, ids = p
            for r in self.signals:
                if r["user_id"] == uid and r["signal_id"] in ids:
                    r["category"] = target

    @contextmanager
    def transaction(self):
        # Snapshot for rollback on failure (mirrors autocommit-off semantics).
        import copy

        snap = (copy.deepcopy(self.tax), copy.deepcopy([dict(s) for s in self.signals]))
        try:
            yield
        except Exception:
            self.tax, self.signals = snap[0], snap[1]
            raise


@pytest.fixture
def store(monkeypatch):
    s = FakeStore()
    config._instances["metadata_store"] = s
    config.invalidate_email_taxonomy_cache()
    yield s
    config._instances.pop("metadata_store", None)
    config.invalidate_email_taxonomy_cache()


# --------------------------------------------------------------------------- #
# Read path
# --------------------------------------------------------------------------- #
def test_defaults_when_no_rows(store):
    cats = et.load_taxonomy("u1")
    slugs = [c["slug"] for c in cats]
    assert slugs == list(et._DEFAULT_SLUGS)  # categories, then labels, other last
    assert cats[-1]["slug"] == "other"
    assert cats[-1]["is_protected"] is True
    assert all(c["enabled"] for c in cats)
    assert et.enabled_slugs("u1") == frozenset(et._DEFAULT_SLUGS)


def test_rename_default_keeps_slug(store):
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="school", label="Kids")])
    )
    cats = {c["slug"]: c for c in et.load_taxonomy("u1")}
    assert cats["school"]["label"] == "Kids"
    assert cats["school"]["is_custom"] is False
    assert "school" in et.enabled_slugs("u1")


def test_disable_default_excluded_and_swept(store):
    store.add_signal("u1", "s1", "src1", "Homework due", "school")
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="school", enabled=False)])
    )
    assert "school" not in et.enabled_slugs("u1")
    # A label's mail falls back to its category.
    assert store.signals[0]["category"] == "admin"


def test_custom_add(store):
    et.put_taxonomy(
        "u1",
        TaxonomyPatch(categories=[CategoryPatchItem(slug="receipts", label="Receipts", sort=10)]),
    )
    cats = {c["slug"]: c for c in et.load_taxonomy("u1")}
    assert cats["receipts"]["is_custom"] is True
    assert "receipts" in et.enabled_slugs("u1")


def test_other_always_enabled_floor(store):
    # Even a stored disabled 'other' row cannot remove it from enabled_slugs.
    store.tax[("u1", "other")] = {"label": "Other", "enabled": False, "sort": 0}
    config.invalidate_email_taxonomy_cache()
    assert "other" in et.enabled_slugs("u1")


# --------------------------------------------------------------------------- #
# label_map (LUM-632) — slug->label for cross-user resolution
# --------------------------------------------------------------------------- #
def test_label_map_defaults(store):
    m = et.label_map("u1")
    # Every default slug present with its default label.
    for slug, label in et.DEFAULT_SEED:
        assert m[slug] == label


def test_label_map_custom_and_renamed(store):
    et.put_taxonomy(
        "u1",
        TaxonomyPatch(
            categories=[
                CategoryPatchItem(slug="a_landlord", label="Landlord", sort=10),
                CategoryPatchItem(slug="school", label="Kids"),
            ]
        ),
    )
    m = et.label_map("u1")
    assert m["a_landlord"] == "Landlord"  # custom
    assert m["school"] == "Kids"  # renamed default keeps slug


def test_label_map_disabled_default_still_resolves(store):
    # A since-disabled default must still resolve to its label (defaults are
    # always present in the effective taxonomy).
    store.add_signal("u1", "s1", "src1", "Homework", "school")
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="school", enabled=False)])
    )
    m = et.label_map("u1")
    assert m["school"] == "School"


# --------------------------------------------------------------------------- #
# Validation (422)
# --------------------------------------------------------------------------- #
def _put_raises(store, patch, code):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        et.put_taxonomy("u1", patch)
    assert exc.value.detail["code"] == code


def test_protected_other_cannot_be_renamed(store):
    _put_raises(
        store,
        TaxonomyPatch(categories=[CategoryPatchItem(slug="other", label="Junk")]),
        "protected_category",
    )


def test_protected_other_cannot_be_disabled(store):
    _put_raises(
        store,
        TaxonomyPatch(categories=[CategoryPatchItem(slug="other", enabled=False)]),
        "protected_category",
    )


def test_bad_slug_charset(store):
    _put_raises(
        store,
        TaxonomyPatch(categories=[CategoryPatchItem(slug="Bad Slug!", label="x")]),
        "bad_slug",
    )


def test_custom_needs_label(store):
    _put_raises(
        store, TaxonomyPatch(categories=[CategoryPatchItem(slug="newcat")]), "label_required"
    )


def test_empty_label(store):
    _put_raises(
        store,
        TaxonomyPatch(categories=[CategoryPatchItem(slug="receipts", label="   ")]),
        "empty_label",
    )


def test_duplicate_slug_in_patch(store):
    patch = TaxonomyPatch(
        categories=[
            CategoryPatchItem(slug="receipts", label="A"),
            CategoryPatchItem(slug="receipts", label="B"),
        ]
    )
    _put_raises(store, patch, "duplicate_slug")


def test_cannot_delete_default(store):
    _put_raises(store, TaxonomyPatch(deletes=["school"]), "cannot_delete_default")


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #
def test_put_rules_and_category_disabled_flag(store):
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="receipts", label="Receipts")])
    )
    et.put_rules(
        "u1",
        [
            RuleItem(
                rule_id="r1",
                priority=10,
                match=RuleMatch(subject_contains=["receipt"]),
                category="receipts",
            )
        ],
    )
    rules = et.list_rules("u1")
    assert rules[0]["category_disabled"] is False
    # Disable the category → the rule becomes dead but is still listed & flagged.
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="receipts", enabled=False)])
    )
    assert et.list_rules("u1")[0]["category_disabled"] is True
    assert et.load_rules("u1") == []  # dead rule skipped on classify path


def test_dead_rule_can_be_resubmitted(store):
    # A rule whose category got disabled must still be re-savable (web does a
    # full-replace PUT) — regression for the enabled_slugs-too-strict bug.
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="receipts", label="Receipts")])
    )
    et.put_rules(
        "u1", [RuleItem(rule_id="r1", match=RuleMatch(subject_contains=["x"]), category="receipts")]
    )
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="receipts", enabled=False)])
    )
    # Re-PUT the same (now dead) rule + a new one — must NOT 422.
    et.put_rules(
        "u1",
        [
            RuleItem(rule_id="r1", match=RuleMatch(subject_contains=["x"]), category="receipts"),
            RuleItem(rule_id="r2", match=RuleMatch(subject_contains=["y"]), category="school"),
        ],
    )
    rules = {r["rule_id"]: r for r in et.list_rules("u1")}
    assert rules["r1"]["category_disabled"] is True
    assert rules["r2"]["category_disabled"] is False


def test_rule_unknown_category_rejected(store):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        et.put_rules(
            "u1", [RuleItem(rule_id="r1", match=RuleMatch(subject_contains=["x"]), category="nope")]
        )
    assert exc.value.detail["code"] == "rule_unknown_category"


def test_empty_match_rejected(store):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        et.put_rules("u1", [RuleItem(rule_id="r1", match=RuleMatch(), category="other")])
    assert exc.value.detail["code"] == "rule_empty_match"


# --------------------------------------------------------------------------- #
# Matcher
# --------------------------------------------------------------------------- #
def test_match_rule_fields():
    assert et.match_rule(
        {"subject_contains": ["ReCeIpT"]}, title="Your Receipt", headers={}, sender=""
    )
    assert et.match_rule({"sender": ["a@b.com"]}, title="", headers={}, sender="A@B.com")
    assert et.match_rule(
        {"sender_domain": ["amazon.com"]}, title="", headers={}, sender="x@mail.amazon.com"
    )
    # AND across fields: subject present but no match → False.
    assert not et.match_rule(
        {"subject_contains": ["nope"], "sender": ["a@b.com"]},
        title="hi",
        headers={},
        sender="a@b.com",
    )
    # bulk_header cannot fire without headers (reclassify context).
    assert not et.match_rule({"bulk_header": True}, title="x", headers={}, sender="")
    # empty match never matches.
    assert not et.match_rule({}, title="x", headers={}, sender="a@b.com")


def test_match_rule_body_contains():
    m = {"body_contains": ["field trip"]}
    # matches when the body is present (full-ingest)...
    assert et.match_rule(
        m, title="Notice", headers={}, sender="", body="Reminder: the FIELD TRIP is Friday"
    )
    # ...and is inert when the body is empty (metadata / HTML-only / reclassify).
    assert not et.match_rule(m, title="Notice", headers={}, sender="", body="")
    # AND with subject: both must hold.
    m2 = {"body_contains": ["invoice"], "subject_contains": ["acme"]}
    assert et.match_rule(m2, title="ACME statement", headers={}, sender="", body="invoice #5")
    assert not et.match_rule(m2, title="other", headers={}, sender="", body="invoice #5")


def test_reclassify_competing_subject_rule_recaptures(store):
    # A signal in 'school' (as if a body rule routed it at ingest) is recaptured
    # by a subject rule at reclassify — documents the accepted subject-only
    # inversion (moves to a valid slug, not corruption).
    et.put_rules(
        "u1",
        [
            RuleItem(
                rule_id="s1",
                priority=50,
                match=RuleMatch(subject_contains=["invoice"]),
                category="bills_finance",
            )
        ],
    )
    store.add_signal("u1", "sig1", "src1", "Invoice for term fees", "school")
    result = et.reclassify("u1", "school")
    assert result["moved"] == 1
    assert store.signals[0]["category"] == "bills_finance"


# --------------------------------------------------------------------------- #
# Reclassify
# --------------------------------------------------------------------------- #
def test_reclassify_no_match_keeps_slug(store):
    # A signal whose subject matches nothing stays put — NOT moved to other.
    store.add_signal("u1", "s1", "src1", "zzz unmatched subject", "school")
    result = et.reclassify("u1", "school")
    assert result == {"slug": "school", "scanned": 1, "moved": 0, "failed": 0}
    assert store.signals[0]["category"] == "school"


def test_reclassify_moves_on_subject_rule(store):
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="receipts", label="Receipts")])
    )
    et.put_rules(
        "u1",
        [
            RuleItem(
                rule_id="r1",
                priority=10,
                match=RuleMatch(subject_contains=["your order"]),
                category="receipts",
            )
        ],
    )
    store.add_signal("u1", "s1", "src1", "Your order has shipped", "other")
    result = et.reclassify("u1", "other")
    assert result["moved"] == 1
    assert store.signals[0]["category"] == "receipts"


def test_reclassify_unknown_slug_404(store):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        et.reclassify("u1", "does_not_exist")
    assert exc.value.status_code == 404


def test_sweep_transaction_rolls_back_on_failure(store):
    # If the sweep UPDATE fails after the taxonomy write, neither is committed.
    store.add_signal("u1", "s1", "src1", "Homework", "school")
    store.fail_next_sweep = True
    from fastapi import HTTPException

    with pytest.raises((RuntimeError, HTTPException)):
        et.put_taxonomy(
            "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="school", enabled=False)])
        )
    config.invalidate_email_taxonomy_cache()
    # Rolled back: category still enabled AND signal not swept.
    assert "school" in et.enabled_slugs("u1")
    assert store.signals[0]["category"] == "school"


def test_cross_user_isolation(store):
    et.put_taxonomy(
        "u1", TaxonomyPatch(categories=[CategoryPatchItem(slug="receipts", label="Receipts")])
    )
    # u2 sees only defaults; u1's custom category is invisible.
    u2_slugs = [c["slug"] for c in et.load_taxonomy("u2")]
    assert "receipts" not in u2_slugs
    assert "receipts" in [c["slug"] for c in et.load_taxonomy("u1")]


# --------------------------------------------------------------------------- #
# Four categories, with labels inside them
# --------------------------------------------------------------------------- #
def _by_slug(user_id="u1"):
    return {c["slug"]: c for c in et.load_taxonomy(user_id)}


def _patch(*items, deletes=()):
    return et.put_taxonomy(
        "u1",
        TaxonomyPatch(categories=[CategoryPatchItem(**i) for i in items], deletes=list(deletes)),
    )


def _row(label, enabled=True, sort=0, **kw):
    return {"label": label, "enabled": enabled, "sort": sort, **kw}


def test_the_four_categories_and_their_labels(store):
    cats = _by_slug()

    assert [c["label"] for c in cats.values() if not c["parent"]] == [
        "People",
        "Admin",
        "Updates",
        "Offers",
    ]
    assert {s: c["parent"] for s, c in cats.items() if c["parent"]} == {
        "school": "admin",
        "insurance_renewal": "admin",
        "bills_finance": "admin",
        "other": "family_personal",
    }
    assert cats["school"]["hint"].startswith("from a school")


def test_an_older_install_keeps_its_names_and_gets_people_back(store):
    store.tax[("u1", "receipts")] = _row("Receipts")
    store.tax[("u1", "promotional_bulk")] = _row("Adverts")
    store.tax[("u1", "family_personal")] = _row("Home", enabled=False)

    cats = _by_slug()

    assert cats["receipts"]["parent"] == "admin"
    assert (cats["promotional_bulk"]["label"], cats["promotional_bulk"]["parent"]) == (
        "Adverts",
        "",
    )
    assert (cats["family_personal"]["label"], cats["family_personal"]["enabled"]) == ("Home", True)
    assert "family_personal" in et.enabled_slugs("u1")


def test_a_new_item_is_a_label_in_admin_unless_it_says_it_is_a_category(store):
    _patch(
        {"slug": "receipts", "label": "Receipts"},
        {"slug": "clubs", "label": "Clubs", "parent": ""},
    )

    assert _by_slug()["receipts"]["parent"] == "admin"
    assert _by_slug()["clubs"]["parent"] == ""
    assert et.category_of("u1", "receipts") == "admin"
    assert et.category_of("u1", "clubs") == "clubs"
    assert et.category_of("u1", "gone") == "family_personal"
    assert "other" not in et.members("u1", "family_personal")


def test_a_label_moves_and_keeps_its_hint(store):
    _patch({"slug": "school", "parent": "updates", "hint": "  letters from the school  "})
    _patch({"slug": "school", "label": "Kids"})  # partial: parent and hint stay

    school = _by_slug()["school"]
    assert (school["parent"], school["hint"]) == ("updates", "letters from the school")
    assert "school" in et.members("u1", "updates")
    _patch({"slug": "school", "hint": ""})
    assert _by_slug()["school"]["hint"].startswith("from a school")


@pytest.mark.parametrize(
    "item,code",
    [
        ({"slug": "school", "parent": "nowhere"}, "unknown_parent"),
        ({"slug": "receipts", "label": "R", "parent": "school"}, "unknown_parent"),
        ({"slug": "admin", "enabled": False}, "category_has_labels"),
        ({"slug": "family_personal", "enabled": False}, "protected_category"),
        ({"slug": "school", "parent": ""}, "kind_fixed"),
        ({"slug": "updates", "parent": "admin"}, "kind_fixed"),
        ({"slug": "other", "parent": "admin"}, "protected_category"),
        ({"slug": "school", "hint": "x" * 401}, "hint_too_long"),
    ],
)
def test_what_a_patch_may_not_do(store, item, code):
    _put_raises(store, TaxonomyPatch(categories=[CategoryPatchItem(**item)]), code)


def test_a_category_is_removed_only_without_labels_that_are_on(store):
    _patch(
        {"slug": "clubs", "label": "Clubs", "parent": ""},
        {"slug": "chess", "label": "Chess", "parent": "clubs"},
    )
    _put_raises(store, TaxonomyPatch(deletes=["clubs"]), "category_has_labels")
    _patch({"slug": "chess", "enabled": False})

    _patch(deletes=["clubs"])

    assert _by_slug()["chess"]["parent"] == "admin"
    assert store.tax[("u1", "chess")]["parent"] == "admin"


def test_mail_of_a_switched_off_label_goes_to_its_category(store):
    store.add_signal("u1", "s1", "src1", "a", "school")
    store.add_signal("u1", "s2", "src1", "b", "bills_finance", extra=["school"])

    _patch({"slug": "school", "enabled": False})

    assert [(s["category"], s["extra_labels"]) for s in store.signals] == [
        ("admin", []),
        ("bills_finance", []),
    ]


def test_mail_of_a_switched_off_category_becomes_not_sure(store):
    store.add_signal("u1", "s1", "src1", "a", "updates")

    _patch({"slug": "updates", "enabled": False})

    assert store.signals[0]["category"] == "other"
