# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Every root-mounted API path that Lumogis Web calls must reach the orchestrator
through Caddy. Anything else falls through to the SPA, which answers index.html.
Static guard: the OpenAPI snapshot, the web client's literals and the Caddyfile.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CADDYFILE = ROOT / "docker" / "caddy" / "Caddyfile"
WEB = ROOT / "clients" / "lumogis-web"

# Routed by their own prefix handles.
PREFIXED = ("/api/", "/v1/", "/mcp/", "/events")


def _web_sources() -> str:
    return "\n".join(
        f.read_text(encoding="utf-8")
        for f in sorted((WEB / "src").rglob("*.ts*"))
        if "generated" not in f.parts and ".test." not in f.name
    )


def _called_by_the_web_app(path: str, sources: str) -> bool:
    prefix, brace, _ = path.partition("{")
    # A literal that starts with the prefix; without a parameter it must end there
    # (or go on with a query).
    end = "" if brace else r"""(?=["'`?]|\$\{)"""
    return re.search(rf"""["'`]{re.escape(prefix)}{end}""", sources) is not None


def _routed_patterns() -> list[str]:
    """Paths of the `handle` blocks that import or proxy to the orchestrator."""
    text = CADDYFILE.read_text(encoding="utf-8")
    matchers = dict(re.findall(r"^\s*(@\w+) \{\s*path (\S+)", text, re.M))
    patterns = []
    blocks = re.findall(r"^\thandle (\S+) \{\n(.*?)^\t\}", text, re.M | re.S)
    for matcher, body in blocks:
        if "import to_orchestrator" in body or "reverse_proxy orchestrator:" in body:
            patterns.append(matchers.get(matcher, matcher))
    return patterns


def _matches(path: str, pattern: str) -> bool:
    # Caddy's path matcher: exact, unless it ends in `*`.
    if pattern.endswith("*"):
        return path.startswith(pattern[:-1])
    return path == pattern


def test_caddy_routes_every_root_path_the_web_app_calls():
    spec = json.loads((WEB / "openapi.snapshot.json").read_text(encoding="utf-8"))
    sources = _web_sources()
    patterns = _routed_patterns()
    called = [
        path
        for path in spec["paths"]
        # "/" is the web app itself.
        if path != "/" and not path.startswith(PREFIXED) and _called_by_the_web_app(path, sources)
    ]
    assert "/me/email-sources/{source_id}/organize" in called  # the scan still finds calls
    unrouted = [
        path
        for path in called
        if not any(_matches(re.sub(r"\{\w+\}", "x", path), p) for p in patterns)
    ]
    assert unrouted == [], f"Caddy sends these to the web app, not the orchestrator: {unrouted}"


def test_caddy_routes_mcp_with_and_without_a_slash():
    """Without the slash the web app's page answered, also while the endpoint is off (LUM-1192)."""
    patterns = _routed_patterns()
    for path in ("/mcp", "/mcp/"):
        assert any(_matches(path, p) for p in patterns), path
