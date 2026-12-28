# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The household-served pages load no third-party assets (LUM-941, trimmed in LUM-960).

The legacy graph page and its vendored scripts are gone; ``dashboard/`` is the
last HTML Core serves. This guard keeps it free of third-party origins in its
markup and CSS.

Limit: the guard inspects markup and CSS, not JavaScript. A script that builds a
URL at runtime (``s.src = ...``, ``fetch(...)``, ``import(...)``) is not
detected.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PAGE_ROOTS = ("orchestrator/dashboard",)

_CSS_URL = re.compile(r"url\(\s*['\"]?\s*(?:https?:)?//", re.IGNORECASE)
_CSS_IMPORT = re.compile(
    r"@import\s+(?:url\(\s*)?['\"]?\s*(?:https?:)?//",
    re.IGNORECASE,
)
_CSS_URL_VALUE = re.compile(
    r"url\(\s*['\"]?\s*((?:https?:)?//[^'\")\s]+)",
    re.IGNORECASE,
)
_CSS_IMPORT_VALUE = re.compile(
    r"@import\s+(?:url\(\s*)?['\"]?\s*((?:https?:)?//[^'\")\s;]+)",
    re.IGNORECASE,
)


class _AssetRefs(HTMLParser):
    """Collect every attribute that makes a browser load or follow an external URL.

    ``src`` on any element, every URL in ``srcset``, ``<link href>``,
    ``<object data>``, ``<base href>`` and the ``style`` attribute of any
    element, plus the text of ``<style>`` blocks. ``<a href>`` is navigation,
    not a load, and is not collected.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[tuple[str, str, str, dict[str, str | None]]] = []
        self.css: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "style":
            self._in_style = True
        for attr, value in attrs:
            if value is None:
                continue
            if attr == "src":
                self.refs.append((tag, attr, value, d))
            elif attr == "srcset":
                for part in value.split(","):
                    url = part.strip().split(" ")[0]
                    if url:
                        self.refs.append((tag, attr, url, d))
            elif attr == "href" and tag in ("link", "base"):
                self.refs.append((tag, attr, value, d))
            elif attr == "data" and tag == "object":
                self.refs.append((tag, attr, value, d))
            elif attr == "style":
                self.css.append(value)

    def handle_endtag(self, tag):
        if tag == "style":
            self._in_style = False

    def handle_data(self, data):
        if self._in_style:
            self.css.append(data)


def _parse(html: str) -> _AssetRefs:
    p = _AssetRefs()
    p.feed(html)
    p.close()
    return p


def external_refs(html: str) -> list[str]:
    """Every third-party URL the markup or CSS would make a browser fetch."""
    p = _parse(html)
    out: list[str] = []
    for _tag, _attr, value, _d in p.refs:
        v = value.strip()
        if v.lower().startswith(("http:", "https:", "//")):
            out.append(v)
    for css in p.css:
        if _CSS_URL.search(css) or _CSS_IMPORT.search(css):
            out.extend(_CSS_URL_VALUE.findall(css))
            out.extend(_CSS_IMPORT_VALUE.findall(css))
    return list(dict.fromkeys(out))  # `@import url(...)` matches both CSS patterns


def _external_refs_in_page(path: Path) -> list[str]:
    return external_refs(path.read_text(encoding="utf-8"))


def _pages() -> list[Path]:
    pages: list[Path] = []
    for root in _PAGE_ROOTS:
        pages.extend(sorted((_REPO_ROOT / root).rglob("*.html")))
    return pages


# 1 ------------------------------------------------------------------------


def test_page_roots_exist():
    """A missing root fails (never skips) so the guard can't pass vacuously."""
    for rel in _PAGE_ROOTS:
        assert (_REPO_ROOT / rel).is_dir(), f"{rel} missing under {_REPO_ROOT}"


# 2 ------------------------------------------------------------------------


def test_no_household_page_loads_external_assets():
    pages = _pages()
    assert len(pages) >= 2, f"expected >= 2 pages, scanned {len(pages)}"
    bad = [
        f"{p.relative_to(_REPO_ROOT)}: {url}" for p in pages for url in _external_refs_in_page(p)
    ]
    assert bad == []


# 3 ------------------------------------------------------------------------


def test_external_refs_detects_cdn_loads():
    """Negative control: the parser really sees every kind of third-party load."""
    html = (
        '<script src="https://cdn.example/x.js"></script>'
        '<script src="//cdn.example/y.js"></script>'
        '<link rel="stylesheet" href="HTTP://cdn.example/z.css">'
        '<style>@import url("https://fonts.example/a.css");</style>'
        '<img src="https://img.example/p.png">'
        '<img srcset="/a.png 1x, https://img.example/b.png 2x">'
        "<style>@font-face{src:URL(HTTPS://fonts.example/f.woff2)}</style>"
        '<div style="background:url(//img.example/bg.png)"></div>'
        '<object data="https://obj.example/o.svg"></object>'
        '<base href="https://base.example/">'
        # The tags the retired graph page used to load, verbatim.
        '<script src="https://cdnjs.cloudflare.com/ajax/libs/cytoscape/3.28.1/'
        'cytoscape.min.js" crossorigin="anonymous"></script>'
        '<script src="https://cdn.jsdelivr.net/npm/alpinejs@3.14.8/dist/cdn.min.js" defer>'
        "</script>"
    )
    found = external_refs(html)
    for needle in (
        "https://cdn.example/x.js",
        "//cdn.example/y.js",
        "HTTP://cdn.example/z.css",
        "https://fonts.example/a.css",
        "https://img.example/p.png",
        "https://img.example/b.png",
        "HTTPS://fonts.example/f.woff2",
        "//img.example/bg.png",
        "https://obj.example/o.svg",
        "https://base.example/",
        "https://cdnjs.cloudflare.com/ajax/libs/cytoscape/3.28.1/cytoscape.min.js",
        "https://cdn.jsdelivr.net/npm/alpinejs@3.14.8/dist/cdn.min.js",
    ):
        assert needle in found, f"{needle} not detected; got {found}"
    assert len(found) == 12

    clean = (
        '<script src="/assets/a.js"></script>'
        '<link rel="icon" href="data:image/svg+xml,%3Csvg%3E">'
        "<button onclick=\"location.href='http://localhost:3080'\">x</button>"
    )
    assert external_refs(clean) == []
