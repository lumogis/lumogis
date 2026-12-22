# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Jupyter notebook extractor for .ipynb files."""

import json

from config import extractor


@extractor(".ipynb")
def extract_notebook(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        notebook = json.load(f)

    parts = []
    for cell in notebook["cells"]:
        if cell["cell_type"] not in ("markdown", "code"):
            continue
        source = cell["source"]
        if isinstance(source, list):
            source = "".join(source)
        parts.append(source)

    return "\n\n".join(parts)
