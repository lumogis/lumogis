# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The strings behind the search vectors: a change here means every vector means something else."""

import pytest

from services import embed_text


def test_each_kind_of_text():
    assert embed_text.document_chunk(["A", "B"], "body") == "A > B\n\nbody"
    assert embed_text.session("x", ["a", "b"]) == "x Topics: a, b"
    assert embed_text.session("x", []) == "x Topics: "
    assert embed_text.entity("Ada", "PERSON", ["maths", "poet"]) == "Ada (PERSON): maths, poet"
    assert embed_text.entity("Ada", "PERSON", []) == "Ada (PERSON)"
    assert embed_text.shared_entity("Ada", "PERSON") == "Ada PERSON"
    assert embed_text.shared_signal("Title", "Summary") == "Title Summary"


@pytest.mark.parametrize("path", [None, [], "A", ["A", 1], {"A": 1}])
def test_a_bad_heading_path_is_ignored(path):
    assert embed_text.document_chunk(path, "body") == "body"
