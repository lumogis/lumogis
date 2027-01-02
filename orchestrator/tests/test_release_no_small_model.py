# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Nothing shipped names the former small model as a default.

``llama3.2:3b`` (``models.yaml`` name ``llama``) is gone. It may stay in comments, in
``standard_model.RETIRED_TAG`` (which keeps a leftover copy from being taken by itself),
in ``standard_model.FORMER_NAMES`` (old saved defaults) and in Ollama's own catalogue.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent.parent
_RETIRED = "llama3.2:3b"
_NAME = "llama"


def _files(*patterns: str) -> list[Path]:
    found = {p for pattern in patterns for p in _ROOT.glob(pattern) if p.is_file()}
    skip = {"node_modules", "tests", "__pycache__", ".venv"}
    return sorted(
        p
        for p in found
        if not skip & set(p.relative_to(_ROOT).parts) and p.name != "ollama_catalog_fallback.json"
    )


_TEXT = _files(
    ".env.example",
    "docker/**/*.env",
    "config/*.yaml",
    "config/*.example",
    "docker-compose*",
    "orchestrator/**/*.sh",
    "scripts/**/*.sh",
    "scripts/**/*.ps1",
    ".github/workflows/*.yml",
)
_PYTHON = _files("orchestrator/**/*.py", "scripts/**/*.py", "stack-control/*.py")


def _rel(path: Path) -> str:
    return str(path.relative_to(_ROOT))


def test_the_scan_finds_the_shipped_files():
    names = {_rel(p) for p in _TEXT + _PYTHON}
    for wanted in (
        ".env.example",
        "config/models.yaml",
        "config/test.env.example",
        "docker/release/example.env",
        "orchestrator/config.py",
        "scripts/install/install.ps1",
        "scripts/release/smoke/release_smoke.py",
        "scripts/eval/chat_injection_eval.py",
    ):
        assert wanted in names, wanted


@pytest.mark.parametrize("path", _TEXT, ids=_rel)
def test_no_setting_names_the_small_model(path):
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        setting = re.sub(r"(^|\s)#.*$", "", line)
        assert _RETIRED not in setting.lower(), f"{_rel(path)}:{number}"
        # "llama" as a value or a list item: KEY=llama, model: llama, [qwen, llama].
        assert not re.search(r"(?:[=:\[,]|^\s*-)\s*[\"']?llama[\"']?\s*(?:[,\]}]|$)", setting), (
            f"{_rel(path)}:{number}"
        )


def test_models_yaml_has_no_llama_entry():
    doc = yaml.safe_load((_ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))
    assert _NAME not in doc["models"]
    assert all(entry.get("model") != _RETIRED for entry in doc["models"].values())


@pytest.mark.parametrize("path", _PYTHON, ids=_rel)
def test_no_code_default_names_the_small_model(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    allowed = {
        id(constant)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and [getattr(t, "id", None) for t in node.targets] in (["RETIRED_TAG"], ["FORMER_NAMES"])
        and path.name == "standard_model.py"
        for constant in ast.walk(node.value)
    }
    bad = [
        f"{_rel(path)}:{node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and node.value in (_NAME, _RETIRED)
        and id(node) not in allowed
    ]
    assert bad == []
