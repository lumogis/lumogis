# SPDX-License-Identifier: AGPL-3.0-only
"""CSV extraction uses real files and the normal extractor registry."""

import logging

import pytest
from adapters.csv_extractor import extract_csv

import config


@pytest.mark.parametrize(
    "contents, expected",
    [
        (
            "Name,City\nAnna,Berlin\nBéla,Budapest\n",
            "Name: Anna; City: Berlin\nName: Béla; City: Budapest",
        ),
        ('Name,Note\nAnna,"one,two"\n', "Name: Anna; Note: one,two"),
        ('Name;Note\nAnna;"one,two"\n', "Name: Anna; Note: one,two"),
        ("Name\tCity\nAnna\tBerlin\n", "Name: Anna; City: Berlin"),
        ("Name\nAnna\n", "Name: Anna"),
    ],
)
def test_extract_csv_labels_cells(tmp_path, contents, expected):
    path = tmp_path / "table.csv"
    path.write_text(contents, encoding="utf-8")
    assert extract_csv(str(path)) == expected


@pytest.mark.parametrize("contents", ["", "\n\n", "Name,City\n"])
def test_extract_csv_without_data_is_empty(tmp_path, contents):
    path = tmp_path / "empty.csv"
    path.write_text(contents, encoding="utf-8")
    assert extract_csv(str(path)) == ""


def test_extract_csv_accepts_utf8_bom(tmp_path):
    path = tmp_path / "excel.csv"
    path.write_text("Name,City\nAnna,Berlin\n", encoding="utf-8-sig")
    assert extract_csv(str(path)) == "Name: Anna; City: Berlin"


def test_extract_csv_preserves_ragged_rows_and_unnamed_columns(tmp_path):
    path = tmp_path / "ragged.csv"
    path.write_text("Name,,City\nAnna,,Berlin,extra\nBen\n", encoding="utf-8")
    assert extract_csv(str(path)) == (
        "Name: Anna; Column 2: ; City: Berlin; Column 4: extra\nName: Ben; Column 2: ; City: "
    )


def test_extract_csv_multiline_cells_stay_on_one_output_line(tmp_path):
    path = tmp_path / "multiline.csv"
    path.write_bytes(b'Name,Note\r\nAnna,"hello\r\nworld"\r\n')
    assert extract_csv(str(path)) == "Name: Anna; Note: hello world"


@pytest.mark.parametrize("row_count, truncated", [(2000, False), (2001, True)])
def test_extract_csv_row_cap(tmp_path, caplog, row_count, truncated):
    path = tmp_path / "large.csv"
    path.write_text("Name\n" + "".join(f"row{n}\n" for n in range(row_count)), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="adapters.csv_extractor"):
        result = extract_csv(str(path))
    assert len(result.splitlines()) == 2000
    assert result.splitlines()[-1] == "Name: row1999"
    assert ("csv_truncated" in caplog.text) == truncated


def test_extract_csv_does_not_parse_records_beyond_the_cap(tmp_path):
    path = tmp_path / "long-tail.csv"
    # The oversized tail would raise csv.Error if the reader consumed the whole file.
    contents = "Name\n" + "row\n" * 2000 + "x" * 200000
    path.write_text(contents, encoding="utf-8")
    assert len(extract_csv(str(path)).splitlines()) == 2000


def test_csv_is_discovered_by_the_extractor_registry():
    assert config.get_extractors()[".csv"] is extract_csv
