# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Jupyter notebook extractor for .ipynb files."""

import json

from services.text_safety import open_text

from config import extractor


def _cells(notebook: object) -> list[dict]:
    """The notebook's cells in order; format 3 (before 2015) keeps them in worksheets."""
    if isinstance(notebook, dict):
        if isinstance(notebook.get("cells"), list):
            return notebook["cells"]
        if isinstance(notebook.get("worksheets"), list):
            return [cell for sheet in notebook["worksheets"] for cell in sheet.get("cells", [])]
    # Raise rather than return "": empty text would clear what an earlier read indexed.
    raise ValueError("not a Jupyter notebook: no cells")


@extractor(".ipynb")
def extract_notebook(path: str) -> str:
    with open_text(path) as f:
        notebook = json.load(f)

    parts = []
    for cell in _cells(notebook):
        # Format 3 has heading cells and keeps the code under "input".
        if cell.get("cell_type") not in ("markdown", "code", "heading"):
            continue
        source = cell.get("source", cell.get("input", ""))
        if isinstance(source, list):
            source = "".join(source)
        parts.append(source)

    return "\n\n".join(parts)
