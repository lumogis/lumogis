# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The "Save to Lumogis" Apple Shortcut (LUM-978), run against the real routes.

A small interpreter plays the few Shortcuts actions the workflow uses. It proves
the steps, the requests and the wording; how iOS itself reads the file is a
check on an iPhone.
"""

from __future__ import annotations

import importlib.util
import io
import json
import plistlib
import re
from pathlib import Path

import pytest
from PIL import Image
from tests.test_capture_tokens import _phone_key
from tests.test_capture_tokens import auth_on  # noqa: F401 -- fixture
from tests.test_capture_tokens import client  # noqa: F401 -- fixture
from tests.test_capture_tokens import store  # noqa: F401 -- fixture
from tests.test_mcp_tokens_routes import _seed

SOURCE = Path(__file__).resolve().parents[2] / "clients/apple-shortcut/build_shortcut.py"
if not SOURCE.is_file():
    pytest.skip("needs the whole repository", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("build_shortcut", SOURCE)
build_shortcut = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_shortcut)

ADDRESS = "http://192.168.1.20"


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 6), "red").save(out, "JPEG")
    return out.getvalue()


JPEG = _jpeg()


class Phone:
    """Plays a workflow. A photo is ``bytes``; everything else is text."""

    def __init__(self, http, workflow: dict, answers: list[str]) -> None:
        self.http = http
        self.actions = workflow["WFWorkflowActions"]
        for question, answer in zip(workflow["WFWorkflowImportQuestions"], answers):
            action = self.actions[question["ActionIndex"]]
            action["WFWorkflowActionParameters"][question["ParameterKey"]] = answer

    def share(self, *items: str | bytes) -> list[str]:
        self.input = list(items)
        self.outputs: dict[str, list] = {}
        self.variables: dict[str, list] = {}
        self.notices: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self._run(0, len(self.actions))
        return self.notices

    def _ref(self, ref: dict) -> list:
        if ref["Type"] == "ExtensionInput":
            return self.input
        if ref["Type"] == "Variable":
            return self.variables.get(ref["VariableName"], [])
        known = {a["WFWorkflowActionParameters"].get("UUID") for a in self.actions}
        assert ref["OutputUUID"] in known
        return self.outputs.get(ref["OutputUUID"], [])

    def _text(self, value) -> str:
        if isinstance(value, str):
            return value
        text = value["Value"]["string"]
        ranges = value["Value"]["attachmentsByRange"]
        for key in sorted(ranges, key=lambda k: -int(re.findall(r"\d+", k)[0])):
            at = int(re.findall(r"\d+", key)[0])
            assert text[at] == "\ufffc"
            text = text[:at] + "\n".join(map(str, self._ref(ranges[key]))) + text[at + 1 :]
        return text

    def _marks(self, start: int) -> dict[int, int]:
        group = self.actions[start]["WFWorkflowActionParameters"]["GroupingIdentifier"]
        return {
            a["WFWorkflowActionParameters"]["WFControlFlowMode"]: i
            for i, a in enumerate(self.actions)
            if a["WFWorkflowActionParameters"].get("GroupingIdentifier") == group
        }

    def _run(self, at: int, end: int) -> None:
        while at < end:
            p = self.actions[at]["WFWorkflowActionParameters"]
            kind = self.actions[at]["WFWorkflowActionIdentifier"].removeprefix(
                "is.workflow.actions."
            )
            if kind == "conditional":
                assert (p["WFControlFlowMode"], p["WFCondition"]) == (0, 100)
                marks = self._marks(at)
                if self._ref(p["WFInput"]["Variable"]["Value"]):
                    self._run(at + 1, marks[1])
                else:
                    self._run(marks[1] + 1, marks[2])
                at = marks[2] + 1
                continue
            if kind == "repeat.each":
                marks = self._marks(at)
                for item in list(self._ref(p["WFInput"]["Value"])):
                    self.variables["Repeat Item"] = [item]
                    self._run(at + 1, marks[2])
                at = marks[2] + 1
                continue
            result = getattr(self, "_do_" + kind.replace(".", "_"))(p)
            if "UUID" in p:
                self.outputs[p["UUID"]] = result
            at += 1

    def _do_gettext(self, p):
        return [self._text(p["WFTextActionText"])]

    def _do_text_replace(self, p):
        assert p["WFReplaceTextRegularExpression"] is True
        text = self._text(p["WFInput"])
        return [re.sub(p["WFReplaceTextFind"], p["WFReplaceTextReplace"], text)]

    def _do_detect_link(self, p):
        texts = [i for i in self._ref(p["WFInput"]["Value"]) if isinstance(i, str)]
        return re.findall(r"https?://\S+", "\n".join(texts))

    def _do_detect_images(self, p):
        return [i for i in self._ref(p["WFInput"]["Value"]) if isinstance(i, bytes)]

    def _do_image_convert(self, p):
        assert p["WFImageFormat"] == "JPEG"
        return self._ref(p["WFInput"]["Value"])

    def _do_getvalueforkey(self, p):
        [answer] = self._ref(p["WFInput"]["Value"])
        value = answer.get(p["WFDictionaryKey"])
        return [] if value is None else [value]

    def _do_appendvariable(self, p):
        self.variables.setdefault(p["WFVariableName"], []).extend(self._ref(p["WFInput"]["Value"]))

    def _do_notification(self, p):
        self.notices.append(p["WFNotificationActionBody"])

    def _do_downloadurl(self, p):
        url = self._text(p["WFURL"])
        assert url.startswith(ADDRESS + "/api/")
        self.requests.append((p["WFHTTPMethod"], url.removeprefix(ADDRESS)))

        def fields(d):
            return {self._text(i["WFKey"]): i for i in d["Value"]["WFDictionaryFieldValueItems"]}

        headers = {k: self._text(i["WFValue"]) for k, i in fields(p["WFHTTPHeaders"]).items()}
        if p["WFHTTPBodyType"] == "JSON":
            sent = {k: self._text(i["WFValue"]) for k, i in fields(p["WFJSONValues"]).items()}
            body = {"json": sent}
        else:
            files = {}
            for k, i in fields(p["WFFormValues"]).items():
                assert i["WFItemType"] == 5
                [photo] = self._ref(i["WFValue"]["Value"]["Value"])
                files[k] = ("IMG_1.jpeg", photo, "image/jpeg")
            body = {"files": files}
        resp = self.http.request(
            p["WFHTTPMethod"], url.removeprefix(ADDRESS), headers=headers, **body
        )
        try:
            return [resp.json()]
        except json.JSONDecodeError:
            return [{}]


@pytest.fixture
def phone(store, auth_on, client):  # noqa: F811
    alice = _seed(store, email="alice@home.lan", role="user")
    key, _ = _phone_key(client, alice)
    # Through the file format and back, as an iPhone would get it.
    workflow = plistlib.loads(plistlib.dumps(build_shortcut.workflow(), fmt=plistlib.FMT_BINARY))
    # Pasted with a slash, a space and a line break.
    return Phone(client, workflow, [f" {ADDRESS}/ \n", f"{key}\n"])


def _notes(store) -> list[dict]:  # noqa: F811
    return list(store.notes_store.captures.values())


@pytest.mark.parametrize(
    "shared", ["https://example.com/a?b=1&c=2", "Buy milk", 'He said "hi"\nand left']
)
def test_links_and_words_become_the_notes_text(phone, store, shared):  # noqa: F811
    assert phone.share(shared) == ["Saved to Lumogis"]
    [note] = _notes(store)
    assert note["text"] == shared
    assert phone.requests == [("POST", "/api/v1/captures")]


def test_photos_become_one_note_with_attachments(phone, store):  # noqa: F811
    assert phone.share(JPEG, JPEG + b"2") == ["Saved to Lumogis"]
    [note] = _notes(store)
    assert note["title"] == "Photo"
    upload = ("POST", f"/api/v1/captures/{note['id']}/attachments")
    assert phone.requests == [("POST", "/api/v1/captures"), upload, upload]


@pytest.mark.parametrize("words", ["https://example.com/a?b=1&c=2", "Buy milk"])
def test_photos_shared_with_a_link_or_words_are_saved_in_the_same_note(phone, store, words):  # noqa: F811
    assert phone.share(words, JPEG, JPEG + b"2") == ["Saved to Lumogis"]
    [note] = _notes(store)
    assert (note["title"], note["text"]) == ("Photo", words)
    upload = ("POST", f"/api/v1/captures/{note['id']}/attachments")
    assert phone.requests == [("POST", "/api/v1/captures"), upload, upload]


def test_a_link_is_never_asked_for_its_images(phone, monkeypatch):
    """On an iPhone that downloads the page and takes its pictures."""
    asked: list = []
    original = Phone._do_detect_images

    def _spy(self, p):
        asked.extend(self._ref(p["WFInput"]["Value"]))
        return original(self, p)

    monkeypatch.setattr(Phone, "_do_detect_images", _spy)
    phone.share("https://example.com/a", JPEG)
    assert asked == [JPEG]


def test_a_photo_too_big_for_notes_is_reported(phone):
    assert phone.share(JPEG, JPEG + b"\x00" * 11 * 1024 * 1024) == [
        "Saved, but some photos could not be added."
    ]


@pytest.mark.parametrize("shared", ["Buy milk", JPEG])
def test_a_revoked_or_mistyped_key_says_where_to_look(phone, store, shared):  # noqa: F811
    phone.actions[1]["WFWorkflowActionParameters"]["WFTextActionText"] = "lmcp_wrong"
    assert phone.share(shared) == [build_shortcut.NOT_SAVED]
    assert _notes(store) == []


def test_two_builds_are_equal():
    assert build_shortcut.workflow() == build_shortcut.workflow()
    ids = [
        a["WFWorkflowActionParameters"]["UUID"]
        for a in build_shortcut.workflow()["WFWorkflowActions"]
        if "UUID" in a["WFWorkflowActionParameters"]
    ]
    assert len(ids) == len(set(ids))
