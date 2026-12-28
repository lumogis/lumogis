# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The legacy graph page and the by-name viz routes are gone (LUM-960).

`/graph/assets/{name}` is `include_in_schema=False` on the old tree, so the
OpenAPI schema can never show it: it is checked over HTTP. The app is built
without a lifespan (`TestClient(main.app)` outside `with`), so nothing starts
FalkorDB or the scheduler.
"""

import pytest
from fastapi.testclient import TestClient

_RETIRED_PATHS = ("/mgm", "/graph/ego", "/graph/path", "/graph/search", "/graph/stats")
_KEPT_PATHS = ("/graph/backfill", "/graph/health", "/tools/query_graph", "/kg/settings")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    import main

    return main.app


def test_openapi_lists_no_retired_path_and_keeps_the_rest(app):
    paths = app.openapi()["paths"]
    for p in _RETIRED_PATHS:
        assert p not in paths, f"{p} should be gone"
    assert not any(p.startswith("/graph/assets") for p in paths)
    for p in _KEPT_PATHS:
        assert p in paths, f"{p} should still be served"


@pytest.mark.parametrize("path", ["/mgm", "/graph/assets/alpine-3.14.8.min.js"])
def test_page_and_asset_routes_answer_404(app, path):
    r = TestClient(app).get(path)
    assert r.status_code == 404
