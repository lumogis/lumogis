# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The shared bearer-token helpers and the four modules that use them (LUM-907)."""

from __future__ import annotations

import hashlib
import re

import pytest

from services import bearer_tokens
from services import mcp_tokens
from services import password_reset
from services import user_invites


def test_generate_makes_tag_plus_base32_body_and_a_matching_lookup_prefix():
    plaintext, prefix = bearer_tokens.generate("lspk_", body_bytes=28)
    assert re.fullmatch(r"lspk_[a-z2-7]{45}", plaintext)
    assert prefix == plaintext[len("lspk_") :][:16] and len(prefix) == 16


def test_two_tokens_differ():
    assert bearer_tokens.generate("x_")[0] != bearer_tokens.generate("x_")[0]


def test_hash_is_sha256_hex_of_the_whole_token():
    assert bearer_tokens.hash_token("lspk_abc") == hashlib.sha256(b"lspk_abc").hexdigest()


def test_a_presented_token_that_is_not_ascii_is_wrong_not_an_error():
    stored = bearer_tokens.hash_token("lspk_abc")
    assert not bearer_tokens.matches(bearer_tokens.hash_token("lspk_\u00e4bc"), stored)


def test_matches_compares_hashes_and_refuses_a_different_one():
    h = bearer_tokens.hash_token("a")
    assert bearer_tokens.matches(h, h)
    assert not bearer_tokens.matches(h, bearer_tokens.hash_token("b"))


@pytest.mark.parametrize(
    ("module", "tag"),
    [(mcp_tokens, "lmcp_"), (user_invites, "linv_"), (password_reset, "prst_")],
)
def test_each_module_keeps_its_own_tag_and_shape(module, tag):
    plaintext, prefix = module._generate_plaintext()
    assert re.fullmatch(tag + r"[a-z2-7]{45}", plaintext)
    assert prefix == plaintext[len(tag) :][:16]
    assert module._hash_plaintext(plaintext) == hashlib.sha256(plaintext.encode()).hexdigest()
