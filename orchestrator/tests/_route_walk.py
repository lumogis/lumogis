# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Route-table walker shared by tests that check which routes exist (LUM-960)."""


def _iter_api_routes(app):
    """Yield all :class:`APIRoute` instances, including under FastAPI
    ``_IncludedRouter`` wrappers (route table flattening broke in newer
    FastAPI — top-level ``app.routes`` no longer exposes nested paths)."""
    from fastapi.routing import APIRoute
    from fastapi.routing import APIRouter

    def _walk(routes):
        for route in routes:
            if isinstance(route, APIRoute):
                yield route
            elif isinstance(route, APIRouter):
                yield from _walk(route.routes)
            elif type(route).__name__ == "_IncludedRouter":
                yield from _walk(route.original_router.routes)
            elif hasattr(route, "routes"):
                yield from _walk(route.routes)

    yield from _walk(app.routes)
