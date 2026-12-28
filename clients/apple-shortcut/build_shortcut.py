#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Build the "Save to Lumogis" Apple Shortcut (LUM-978).

The Shortcut is written here as code, so a change can be read in a diff. This
writes the unsigned file; a Mac signs it, because iPhones refuse to import an
unsigned one. See README.md. Python standard library only.
"""

from __future__ import annotations

import argparse
import plistlib
import uuid
from pathlib import Path
from typing import Any

NAME = "Save to Lumogis"
DEFAULT_OUTPUT = Path(__file__).with_name("build") / f"{NAME}.unsigned.shortcut"

_SHORTCUT_INPUT: dict[str, Any] = {"Type": "ExtensionInput"}
_REPEAT_ITEM: dict[str, Any] = {"Type": "Variable", "VariableName": "Repeat Item"}
_WORDS: dict[str, Any] = {"Type": "Variable", "VariableName": "Words"}
_PHOTOS: dict[str, Any] = {"Type": "Variable", "VariableName": "Photos"}
_HAS_VALUE = 100
_START, _MIDDLE, _END = 0, 1, 2
_TEXT_ITEM, _FILE_ITEM = 0, 5


def _id(name: str) -> str:
    """The same id on every build, so two builds of one source are equal."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"https://lumogis.app/shortcut/{name}")).upper()


def _output(name: str) -> dict[str, Any]:
    return {"Type": "ActionOutput", "OutputUUID": _id(name), "OutputName": name}


def _attachment(ref: dict[str, Any]) -> dict[str, Any]:
    return {"Value": ref, "WFSerializationType": "WFTextTokenAttachment"}


def _text(*parts: str | dict[str, Any]) -> dict[str, Any]:
    """Text with variables in it; each variable sits at a U+FFFC placeholder."""
    string = ""
    ranges: dict[str, Any] = {}
    for part in parts:
        if isinstance(part, str):
            string += part
        else:
            ranges[f"{{{len(string)}, 1}}"] = part
            string += "\ufffc"
    return {
        "Value": {"string": string, "attachmentsByRange": ranges},
        "WFSerializationType": "WFTextTokenString",
    }


def _fields(*items: tuple[str, int, dict[str, Any]]) -> dict[str, Any]:
    return {
        "Value": {
            "WFDictionaryFieldValueItems": [
                {"WFItemType": kind, "WFKey": _text(key), "WFValue": value}
                for key, kind, value in items
            ]
        },
        "WFSerializationType": "WFDictionaryFieldValue",
    }


def _action(identifier: str, name: str | None = None, **params: Any) -> dict[str, Any]:
    if name is not None:
        params |= {"UUID": _id(name), "CustomOutputName": name}
    return {
        "WFWorkflowActionIdentifier": f"is.workflow.actions.{identifier}",
        "WFWorkflowActionParameters": params,
    }


def _if_has_value(group: str, ref: dict[str, Any]) -> dict[str, Any]:
    return _action(
        "conditional",
        GroupingIdentifier=_id(group),
        WFControlFlowMode=_START,
        WFCondition=_HAS_VALUE,
        WFInput={"Type": "Variable", "Variable": _attachment(ref)},
    )


def _flow(kind: str, group: str, mode: int) -> dict[str, Any]:
    return _action(kind, GroupingIdentifier=_id(group), WFControlFlowMode=mode)


def _post(name: str, *path: str | dict[str, Any], **body: Any) -> dict[str, Any]:
    return _action(
        "downloadurl",
        name,
        WFURL=_text(_output("Address"), "/api/v1/captures", *path),
        Advanced=True,
        ShowHeaders=True,
        WFHTTPMethod="POST",
        WFHTTPHeaders=_fields(
            ("Authorization", _TEXT_ITEM, _text("Bearer ", _output("Phone key")))
        ),
        **body,
    )


def _create_note(name: str, **fields: dict[str, Any]) -> dict[str, Any]:
    values = _fields(*((key, _TEXT_ITEM, value) for key, value in fields.items()))
    return _post(name, WFHTTPBodyType="JSON", WFJSONValues=values)


def _append(variable: str, ref: dict[str, Any]) -> dict[str, Any]:
    return _action("appendvariable", WFVariableName=variable, WFInput=_attachment(ref))


def _value(name: str, key: str, source: str) -> dict[str, Any]:
    return _action(
        "getvalueforkey",
        name,
        WFGetDictionaryValueType="Value",
        WFDictionaryKey=key,
        WFInput=_attachment(_output(source)),
    )


def _notify(body: str) -> dict[str, Any]:
    return _action(
        "notification",
        WFNotificationActionTitle="Lumogis",
        WFNotificationActionBody=body,
        WFNotificationActionSound=False,
    )


NOT_SAVED = "Not saved. Check the phone key in Lumogis: Settings, Phone app."


def _actions() -> list[dict[str, Any]]:
    return [
        # 0 and 1 are filled in by the two questions asked when the Shortcut is added.
        _action("gettext", "Typed address", WFTextActionText=""),
        _action("gettext", "Typed key", WFTextActionText=""),
        # A copied address or key often ends in a slash, a space or a line break.
        _action(
            "text.replace",
            "Address",
            WFInput=_text(_output("Typed address")),
            WFReplaceTextFind=r"^\s+|[\s/]+$",
            WFReplaceTextReplace="",
            WFReplaceTextRegularExpression=True,
        ),
        _action(
            "text.replace",
            "Phone key",
            WFInput=_text(_output("Typed key")),
            WFReplaceTextFind=r"\s+",
            WFReplaceTextReplace="",
            WFReplaceTextRegularExpression=True,
        ),
        # A share can hold words and photos together, so each item is sorted by itself.
        _action(
            "repeat.each",
            GroupingIdentifier=_id("each item"),
            WFControlFlowMode=_START,
            WFInput=_attachment(_SHORTCUT_INPUT),
        ),
        # Links first: asking a link for its images would download the page.
        _action("detect.link", "Item links", WFInput=_attachment(_REPEAT_ITEM)),
        _if_has_value("item has link", _output("Item links")),
        _append("Words", _REPEAT_ITEM),
        _flow("conditional", "item has link", _MIDDLE),
        _action("detect.images", "Item images", WFInput=_attachment(_REPEAT_ITEM)),
        _if_has_value("item has images", _output("Item images")),
        _append("Photos", _output("Item images")),
        _flow("conditional", "item has images", _MIDDLE),
        _append("Words", _REPEAT_ITEM),
        _flow("conditional", "item has images", _END),
        _flow("conditional", "item has link", _END),
        _flow("repeat.each", "each item", _END),
        _if_has_value("photos", _PHOTOS),
        _create_note("Photo note", title=_text("Photo"), text=_text(_WORDS)),
        _value("Photo note id", "capture_id", "Photo note"),
        _if_has_value("photo note saved", _output("Photo note id")),
        _action(
            "repeat.each",
            GroupingIdentifier=_id("each photo"),
            WFControlFlowMode=_START,
            WFInput=_attachment(_PHOTOS),
        ),
        # iPhone photos are HEIC, which notes don't take.
        _action(
            "image.convert",
            "JPEG",
            WFInput=_attachment(_REPEAT_ITEM),
            WFImageFormat="JPEG",
            WFImageCompressionQuality=0.8,
            WFImagePreserveMetadata=True,
        ),
        _post(
            "Upload",
            "/",
            _output("Photo note id"),
            "/attachments",
            WFHTTPBodyType="Form",
            WFFormValues=_fields(
                (
                    "file",
                    _FILE_ITEM,
                    {
                        "Value": _attachment(_output("JPEG")),
                        "WFSerializationType": "WFTokenAttachmentParameterState",
                    },
                )
            ),
        ),
        _value("Uploaded id", "id", "Upload"),
        _if_has_value("photo uploaded", _output("Uploaded id")),
        _flow("conditional", "photo uploaded", _MIDDLE),
        # Any value marks a failure; the answer itself can be empty.
        _append("Failed", _output("Photo note id")),
        _flow("conditional", "photo uploaded", _END),
        _flow("repeat.each", "each photo", _END),
        _if_has_value("some failed", {"Type": "Variable", "VariableName": "Failed"}),
        _notify("Saved, but some photos could not be added."),
        _flow("conditional", "some failed", _MIDDLE),
        _notify("Saved to Lumogis"),
        _flow("conditional", "some failed", _END),
        _flow("conditional", "photo note saved", _MIDDLE),
        _notify(NOT_SAVED),
        _flow("conditional", "photo note saved", _END),
        _flow("conditional", "photos", _MIDDLE),
        _create_note("Note", text=_text(_SHORTCUT_INPUT)),
        _value("Note id", "capture_id", "Note"),
        _if_has_value("note saved", _output("Note id")),
        _notify("Saved to Lumogis"),
        _flow("conditional", "note saved", _MIDDLE),
        _notify(NOT_SAVED),
        _flow("conditional", "note saved", _END),
        _flow("conditional", "photos", _END),
    ]


def _question(index: int, text: str, default: str) -> dict[str, Any]:
    return {
        "ActionIndex": index,
        "Category": "Parameter",
        "ParameterKey": "WFTextActionText",
        "Text": text,
        "DefaultValue": default,
    }


def workflow() -> dict[str, Any]:
    return {
        "WFWorkflowName": NAME,
        "WFWorkflowActions": _actions(),
        "WFWorkflowImportQuestions": [
            _question(0, "Your Lumogis address, as shown with the phone key", "http://"),
            _question(1, "Your phone key (starts with lmcp_)", ""),
        ],
        # In the share sheet; Siri, the Action button, Back Tap and widgets need no entry.
        "WFWorkflowTypes": ["ActionExtension"],
        # No Safari page: Safari then hands over the page's link.
        "WFWorkflowInputContentItemClasses": [
            "WFURLContentItem",
            "WFStringContentItem",
            "WFRichTextContentItem",
            "WFImageContentItem",
        ],
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowHasShortcutInputVariables": True,
        # Started without anything shared (Siri, the Action button): ask for words.
        "WFWorkflowNoInputBehavior": {
            "Name": "WFWorkflowNoInputBehaviorAskForInput",
            "Parameters": {"ItemClass": "WFStringContentItem"},
        },
        "WFWorkflowIcon": {
            "WFWorkflowIconStartColor": 463140863,
            "WFWorkflowIconGlyphNumber": 59693,
        },
        "WFWorkflowClientVersion": "3218.0.4.100",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", nargs="?", type=Path, default=DEFAULT_OUTPUT)
    output: Path = parser.parse_args().output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(plistlib.dumps(workflow(), fmt=plistlib.FMT_BINARY))
    print(output)


if __name__ == "__main__":
    main()
