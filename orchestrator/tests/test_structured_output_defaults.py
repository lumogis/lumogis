# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-975: nothing unmeasured ships switched on.

Every grammar flag ships ``False``, every new temperature ``None`` and every retry mode at
today's behaviour, unless the line directly above the constant is a ``# measured:`` comment
holding the live numbers that justified the change. A flag flipped without numbers fails CI.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

ORCH = Path(__file__).resolve().parent.parent

# module -> {constant: today's value}
_DEFAULTS: dict[str, dict[str, object]] = {
    "services.entities": {"_EXTRACT_CONSTRAIN": False, "_EXTRACT_RETRY": "resample"},
    "services.mcp_write": {"_RELATIONS_CONSTRAIN": False, "_RELATIONS_RETRY": "none"},
    "services.signal_processor": {
        "_SIGNAL_CONSTRAIN": False,
        "_SIGNAL_RETRY": "none",
        "_EMAIL_CONSTRAIN": False,
        "_EMAIL_TEMPERATURE": None,
        "_EMAIL_RETRY": "none",
    },
    "services.memory": {
        "_SUMMARY_CONSTRAIN": False,
        "_SUMMARY_TEMPERATURE": None,
        "_SUMMARY_RETRY": "none",
    },
    "plugins.graph.temporal_pipeline": {
        "_VALID_AT_CONSTRAIN": False,
        "_VALID_AT_TEMPERATURE": None,
        "_VALID_AT_RETRY": "none",
        "_JUDGE_CONSTRAIN": False,
        "_JUDGE_RETRY": "none",
    },
}

_MEASURED = re.compile(r"^\s*#\s*measured:")


def is_measured(line_above: str) -> bool:
    return bool(_MEASURED.match(line_above))


def _line_above(module_name: str, const: str) -> str:
    path = ORCH / (module_name.replace(".", "/") + ".py")
    lines = path.read_text().splitlines()
    pattern = re.compile(rf"^{re.escape(const)}\b[^=]*=")
    hits = [i for i, line in enumerate(lines) if pattern.match(line)]
    assert len(hits) == 1, f"{module_name}.{const}: expected one assignment, found {len(hits)}"
    return lines[hits[0] - 1] if hits[0] else ""


_CASES = [(m, c, v) for m, consts in _DEFAULTS.items() for c, v in consts.items()]


@pytest.mark.parametrize(("module_name", "const", "default"), _CASES)
def test_a_lever_is_at_todays_value_unless_a_measured_line_sits_above_it(
    module_name, const, default
):
    module = importlib.import_module(module_name)
    above = _line_above(module_name, const)
    if is_measured(above):
        return  # switched on from numbers; the line holds them
    assert getattr(module, const) == default, (
        f"{module_name}.{const} is not at today's value ({default!r}) and has no "
        "'# measured:' line directly above it"
    )
    assert "unmeasured" in above, f"{module_name}.{const} needs its '# unmeasured:' line"


def test_the_checker_cannot_pass_vacuously():
    assert is_measured("# measured: baseline 3/16, schema-on 1/16, 4.1 s median")
    assert is_measured("    # measured: x")
    assert not is_measured("# unmeasured: switch on only from Pass 4 numbers")
    assert not is_measured("_X = 1")
    assert not is_measured("")


def test_the_checker_reads_the_real_files_and_finds_each_constant_once():
    for module_name, consts in _DEFAULTS.items():
        for const in consts:
            assert "unmeasured" in _line_above(module_name, const)


def test_a_switched_on_flag_without_numbers_would_be_caught(monkeypatch):
    module = importlib.import_module("services.entities")
    monkeypatch.setattr(module, "_EXTRACT_CONSTRAIN", True)
    above = _line_above("services.entities", "_EXTRACT_CONSTRAIN")
    assert (
        not is_measured(above)
        and module._EXTRACT_CONSTRAIN != _DEFAULTS["services.entities"]["_EXTRACT_CONSTRAIN"]
    )
