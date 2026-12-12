# SPDX-License-Identifier: AGPL-3.0-only
"""Extract readable, labelled rows from CSV files using only the standard library."""

import csv
import logging
from itertools import islice
from itertools import zip_longest

from config import extractor

_log = logging.getLogger(__name__)
# Cap data records here so large CSV files do not produce unbounded indexable text.
_MAX_ROWS = 2000
_SAMPLE_CHARS = 8192


@extractor(".csv")
def extract_csv(path: str) -> str:
    """Return at most 2,000 data rows as ``Header: value; Header: value`` lines."""
    with open(path, encoding="utf-8-sig", newline="") as source:
        sample = source.read(_SAMPLE_CHARS)
        source.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel

        reader = csv.reader(source, dialect)
        headers = next((row for row in reader if row), [])
        if not headers:
            return ""

        lines = []
        for row in islice(reader, _MAX_ROWS):
            if not any(value.strip() for value in row):
                continue
            cells = []
            for column, (header, value) in enumerate(zip_longest(headers, row, fillvalue=""), 1):
                label = " ".join(header.splitlines()).strip() or f"Column {column}"
                text = " ".join(value.splitlines()).strip()
                cells.append(f"{label}: {text}")
            lines.append("; ".join(cells))
        if source.read(1):
            _log.warning("csv_truncated: limited extraction to %s data rows", _MAX_ROWS)
        return "\n".join(lines)
