# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Jupyter notebook extractor (.ipynb): text and code, no outputs."""

import json

import pytest
from adapters.notebook_extractor import extract_notebook

import config


def test_keeps_text_and_drop_outputs(tmp_path):
    notebook = {
        "cells": [
            {"cell_type": "markdown", "source": ["# Title\n", "notes"]},
            {
                "cell_type": "code",
                "source": "x = 1",
                "outputs": [{"data": {"image/png": "iVBORbase64"}}],
            },
        ]
    }

    path = tmp_path / "demo.ipynb"
    path.write_text(json.dumps(notebook), encoding="utf-8")
    assert extract_notebook(str(path)) == "# Title\nnotes\n\nx = 1"


def test_reads_format_3_notebooks(tmp_path):
    notebook = {
        "nbformat": 3,
        "worksheets": [
            {
                "cells": [
                    {"cell_type": "heading", "level": 1, "source": ["Title"]},
                    {
                        "cell_type": "code",
                        "input": ["x = 1\n", "y = 2"],
                        "outputs": [{"output_type": "display_data", "png": "iVBORbase64"}],
                    },
                ]
            },
            {"cells": [{"cell_type": "markdown", "source": "second sheet"}]},
        ],
    }
    path = tmp_path / "old.ipynb"
    path.write_text(json.dumps(notebook), encoding="utf-8")
    assert extract_notebook(str(path)) == "Title\n\nx = 1\ny = 2\n\nsecond sheet"


@pytest.mark.parametrize("contents", ["", "not json", "[]", '{"nbformat": 4}'])
def test_a_file_that_is_not_a_notebook_raises(tmp_path, contents):
    path = tmp_path / "broken.ipynb"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError):
        extract_notebook(str(path))


def test_a_broken_notebook_is_a_failed_read_not_a_crash(tmp_path):
    from services.extract_read import read_text

    path = tmp_path / "broken.ipynb"
    path.write_text('{"cells": [', encoding="utf-8")
    outcome = read_text(str(path), ".ipynb", ocr_time_budget_s=1)
    assert outcome.text is None
    assert outcome.error == "extract_failed"


def test_ipynb_is_registered():
    assert config.get_extractors()[".ipynb"] is extract_notebook


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_reads_a_notebook_with_a_byte_order_mark(tmp_path, encoding):
    notebook = {"cells": [{"cell_type": "markdown", "source": "Müller"}]}
    path = tmp_path / "bom.ipynb"
    path.write_text(json.dumps(notebook, ensure_ascii=False), encoding=encoding)
    assert extract_notebook(str(path)) == "Müller"
