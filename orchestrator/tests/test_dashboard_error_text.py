# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The dashboard shows the message of a structured error, not "[object Object]" (LUM-960).

A 422 from ``PUT /settings`` carries ``{"detail": {"code": ..., "message": ...}}``;
``new Error(body.detail || ...)`` stringifies that object. Every place the page
turns an error body into text goes through ``errText`` instead.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_HTML = Path(__file__).resolve().parents[1] / "dashboard" / "index.html"


def _source() -> str:
    return _HTML.read_text(encoding="utf-8")


def _err_text_source() -> str:
    m = re.search(r"function errText\(.*?\n\}\n", _source(), re.DOTALL)
    assert m, "errText not found"
    return m.group(0)


def test_err_text_helper_exists() -> None:
    assert "function errText(" in _source()


def test_no_raw_detail_in_thrown_errors() -> None:
    src = _source()
    assert re.findall(r"throw new Error\(\s*\w+\.detail\s*\|\|", src) == []
    assert re.findall(r"\$\{\s*\w+\.detail\s*\|\|", src) == []


def test_err_text_behaviour() -> None:
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("node is required in CI to run the dashboard errText check")
        pytest.skip("node is not installed")
    script = (
        _err_text_source()
        + "\nconst out = ["
        + "errText({detail: 'x'}, 'fb'),"
        + "errText({detail: {message: 'm'}}, 'fb'),"
        + "errText({detail: {code: 'c'}}, 'fb'),"
        + "errText({}, 'fb'),"
        + "errText(null, 'fb')];"
        + "console.log(JSON.stringify(out));"
    )
    res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    assert res.stdout.strip() == '["x","m","fb","fb","fb"]'
