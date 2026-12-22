import json

from adapters.notebook_extractor import extract_notebook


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
