# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A library that logs a warning and goes on must fail the request (``engines._loud``)."""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

import pytest
from engines import EngineError
from engines import _loud


def test_a_skipped_pattern_is_an_error():
    with pytest.raises(TimeoutError):
        with _loud("presidio-analyzer", "timed out", TimeoutError):
            logging.getLogger("presidio-analyzer").warning(
                "Regex pattern '%s' timed out after %s seconds, skipping.", "p", 2
            )


def test_a_replaced_record_is_an_error():
    with pytest.raises(EngineError):
        with _loud("gliner2"):
            logging.getLogger("gliner2.processor").warning("fallback record")


def test_other_messages_and_other_threads_do_not_matter():
    with _loud("presidio-analyzer", "timed out", TimeoutError):
        logging.getLogger("presidio-analyzer").warning("something else")
        other = threading.Thread(
            target=logging.getLogger("presidio-analyzer").warning, args=("timed out",)
        )
        other.start()
        other.join()
    assert logging.getLogger("presidio-analyzer").handlers == []


def test_one_torch_version():
    """The Dockerfile installs torch; the other packages are resolved for requirements.in's."""
    root = Path(__file__).resolve().parents[1]
    pins = [
        re.findall(r"(?<![\w-])torch==([\w.+]+)", (root / name).read_text(encoding="utf-8"))
        for name in ("Dockerfile", "requirements.in")
    ]
    assert all(len(found) == 1 for found in pins), pins
    assert pins[0] == pins[1]
