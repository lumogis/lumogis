# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Overlay ports that must publish on loopback only.

``docker-compose.activepieces.yml`` gives the container the database login and
runs flows unsandboxed, and on a fresh install whoever opens the page first can
make an account. ``docker-compose.egress.yml`` has a bridge into the isolated
mock capability that only a probe on this computer needs. These tests stop a
silent revert to ``"8080:80"`` or ``"18080:18080"``.
"""

from __future__ import annotations

import pytest
from tests._compose_helpers import find_repo_root
from tests._compose_helpers import host_ip
from tests._compose_helpers import load_compose


@pytest.mark.parametrize(
    ("filename", "service"),
    [
        ("docker-compose.activepieces.yml", "activepieces"),
        ("docker-compose.egress.yml", "mock-capability-host-bridge"),
    ],
)
def test_overlay_ports_bind_loopback_only(filename, service):
    overlay = find_repo_root(filename) / filename
    ports = load_compose(overlay)["services"][service]["ports"]
    assert ports, f"{service} is published on this computer"
    for entry in ports:
        assert host_ip(entry) == "127.0.0.1", f"{filename} publishes {entry!r} beyond loopback"
