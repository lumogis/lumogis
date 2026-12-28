# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Core's preview with the text cleaner's own patterns and household names. Made-up people only.

The fake cleaner of ``tests/test_cleaned_question.py`` returns exact values, so it never shows
what Core makes of a find that the real code widens or cuts. Here the cleaner's ``detect``,
``household`` and ``rules`` run as they are; only its two language models find nothing.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
from ports.text_cleaner import CleanItem
from tests.test_cleaned_question import _ask
from tests.test_cleaned_question import _Online
from tests.test_cleaned_question import _said
from tests.test_cleaned_question import _send
from tests.test_cleaned_question import w  # noqa: F401 - fixture

from services import cleaned_question as cq

# The fixture ``w`` replaces the household lookup; the list's tests need the real one.
_HOUSEHOLD = cq._household

_FOLDER = Path(__file__).resolve().parents[2] / "services" / "lumogis-cleaner"
if not _FOLDER.is_dir():
    pytest.skip("the text cleaner is not in this checkout", allow_module_level=True)


def _load():
    """The cleaner's modules, without leaving their short names behind for other tests."""
    before = set(sys.modules)
    sys.path.insert(0, str(_FOLDER))
    try:
        return importlib.import_module("detect")
    finally:
        sys.path.remove(str(_FOLDER))
        for name in {"detect", "household", "rules"} - before:
            sys.modules.pop(name, None)


detect = _load()


class _Cleaner:
    def __init__(self):
        self.detector = detect.Detector(lambda text, language: ([], []), lambda text, language: [])

    def find(self, text, *, names=(), terms=(), language="auto"):
        items, _language = self.detector.detect(
            text,
            language=language,
            names=list(names),
            terms=list(terms),
            deadline=detect.Deadline(30),
        )
        return tuple(CleanItem(i.start, i.end, i.type, i.unsure) for i in items)


@pytest.mark.parametrize(
    ("people", "question", "sent"),
    [
        (
            ["Anna"],
            "Can you tell Anna I will be late? Anna is waiting.",
            "Can you tell [PERSON_1] I will be late? [PERSON_1] is waiting.",
        ),
        (["Anna"], "Hi Anna I'm late, is Anna in?", "Hi [PERSON_1] I'm late, is [PERSON_1] in?"),
        (["Anna Smith"], "Ask J. Smith today.", "Ask [PERSON_1] today."),
        (["Anna Smith"], "Ask Anna I. Smith today.", "Ask [PERSON_1] today."),
        (["Tom"], "Ask Tom A. about it, not Tom a book.", "Ask [PERSON_1]. about it, not"),
        (["Anna Meier"], "Annas Geburtstag ist morgen.", "[PERSON_1]s Geburtstag ist morgen."),
        (["Stefan"], "Wo ist Stefans Auto?", "Wo ist [PERSON_1]s Auto?"),
        (["Anna Meier"], "Wo ist Anna Meier?", "Wo ist [PERSON_1]?"),
        (["Anna Meier"], "wo ist anna meier?", "wo ist [PERSON_1]?"),
        (["Anna Meier"], "Wo ist Anna Meiers Hund?", "Wo ist [PERSON_1]s Hund?"),
        (["Anna Meier"], "Where is Anna Meier's dog?", "Where is [PERSON_1]'s dog?"),
        (["Anna Meier"], "Wo ist Anna Meier-Schmidt?", "Wo ist [PERSON_1]?"),
        (["Meier Schmidt"], "Wo ist Anna-Meier Schmidt?", "Wo ist [PERSON_1]?"),
        (
            ["Anna Smith", "John Smith"],
            "Anna Smith and John Smith",
            "[PERSON_1] and [PERSON_2]",
        ),
    ],
)
def test_the_real_household_search_and_core_agree(w, people, question, sent):  # noqa: F811
    w.cleaner = _Cleaner()
    w.people = [(n,) for n in people]
    preview = _ask(question)
    if people == ["Tom"]:
        assert preview.text.startswith(sent) and preview.text.endswith(" a book.")
    else:
        assert preview.text == sent
    _Online.reply = preview.text
    assert _said(_send(preview)) == question


@pytest.mark.parametrize(
    ("people", "question", "sent", "values"),
    [
        (
            "Peter Lang",
            "Frau Peters rief Peter an.",
            "Frau [PERSON_1] rief [PERSON_2] an.",
            ["Peters", "Peter"],
        ),
        (
            "Klaus Peters",
            "Herr Peters trifft Peter.",
            "Herr [PERSON_1] trifft [PERSON_2].",
            ["Peters", "Peter"],
        ),
        ("William Hart", "Hi Mr Williams, can we meet?", None, ["Mr Williams"]),
        ("William Hart", "Which films did Robin Williams make?", None, ["Williams"]),
        (
            "William Hart",
            "Which films did Robin Williams make? Ask William.",
            "Which films did Robin [PERSON_1] make? Ask [PERSON_2].",
            ["Williams", "William"],
        ),
        (
            "Robert",
            "Is Dr Roberts nicer than Robert?",
            "Is Dr [PERSON_1] nicer than [PERSON_2]?",
            ["Roberts", "Robert"],
        ),
        (
            "Peter Lang",
            "Eva Peters hat Peter Lang eingeladen. Kommt Frau Peters mit Peter?",
            "Eva [PERSON_2] hat [PERSON_1] eingeladen. Kommt Frau [PERSON_2] mit [PERSON_1]?",
            ["Peter Lang", "Peters"],
        ),
        # Still cut: the "s" of a full household name.
        (
            "Anna Meier",
            "Wo ist Anna Meiers Hund?",
            "Wo ist [PERSON_1]s Hund?",
            ["Anna Meier"],
        ),
    ],
)
def test_the_real_household_search_keeps_a_surname_in_s(w, people, question, sent, values):  # noqa: F811
    w.cleaner = _Cleaner()
    w.people = [(people,)]
    preview = _ask(question)
    if sent:
        assert preview.text == sent
    assert [i.value for i in preview.items] == values
    _Online.reply = " / ".join(i.label for i in preview.items)
    assert _said(_send(preview)) == " / ".join(values)


@pytest.mark.parametrize("known", [[], ["Annika", "Anni"]], ids=["unknown", "known as two"])
@pytest.mark.parametrize(
    ("question", "sent", "back"),
    [
        ("Can Anni come?", "Can [PERSON_1] come?", "Can Anni come?"),
        ("Can Annika come?", "Can [PERSON_1] come?", "Can Annika come?"),
        (
            "Is Anni here? Annika is late.",
            "Is [PERSON_1] here? [PERSON_1] is late.",
            "Is Annika here? Annika is late.",
        ),
    ],
)
def test_the_names_of_one_line_of_the_list_are_one_person(
    w,  # noqa: F811
    monkeypatch,
    known,
    question,
    sent,
    back,
):
    w.cleaner = _Cleaner()
    w.store.app_settings["hidden_names"] = "Annika, Anni"
    rows = [{"name": n, "aliases": [], "entity_type": "PERSON"} for n in known]
    w.store.fetch_all = lambda query, params=None: rows if "FROM entities" in query else []
    monkeypatch.setattr(cq, "_household", _HOUSEHOLD)
    preview = _ask(question)
    assert preview.text == sent
    _Online.reply = preview.text
    assert _said(_send(preview)) == back


def _with_list(w, monkeypatch, stored, known=()):  # noqa: F811
    """The real household lookup, with this list and these known people."""
    w.cleaner = _Cleaner()
    w.store.app_settings["hidden_names"] = stored
    rows = [{"name": n, "aliases": [], "entity_type": "PERSON"} for n in known]
    w.store.fetch_all = lambda query, params=None: rows if "FROM entities" in query else []
    monkeypatch.setattr(cq, "_household", _HOUSEHOLD)


@pytest.mark.parametrize(
    ("question", "sent"),
    [
        (
            "Renate Kohl is 80 and Ilse Braun is 75. Who is older?",
            "[PERSON_1] is 80 and [PERSON_2] is 75. Who is older?",
        ),
        (
            "Is Renate Kohl or Ilse Braun the older Oma?",
            "Is [PERSON_1] or [PERSON_2] the older [PERSON_3]?",
        ),
    ],
)
def test_a_name_on_two_lines_does_not_make_one_person_of_them(
    w,  # noqa: F811
    monkeypatch,
    question,
    sent,
):
    _with_list(w, monkeypatch, "Renate Kohl, Oma\nIlse Braun, oma")
    preview = _ask(question)
    assert preview.text == sent
    _Online.reply = preview.text
    assert _said(_send(preview)) == question


def test_a_line_written_twice_stays_one_person(w, monkeypatch):  # noqa: F811
    _with_list(w, monkeypatch, "Annika, Anni\nanni, Annika")
    preview = _ask("Is Anni here? Annika is late.")
    assert preview.text == "Is [PERSON_1] here? [PERSON_1] is late."


def test_a_line_with_the_full_name_joins_the_known_person(w, monkeypatch):  # noqa: F811
    _with_list(w, monkeypatch, "Annika Meier, Annika, Anni", known=["Annika Meier"])
    preview = _ask("Annika Meier is here. Annika is late. Can Anni swim?")
    assert preview.text == "[PERSON_1] is here. [PERSON_1] is late. Can [PERSON_1] swim?"
    _Online.reply = preview.text
    assert _said(_send(preview)) == (
        "Annika Meier is here. Annika Meier is late. Can Annika Meier swim?"
    )
