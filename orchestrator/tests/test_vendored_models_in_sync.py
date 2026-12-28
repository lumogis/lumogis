# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Ensure the KG service's vendored files stay in sync with Core after ``make sync-vendored``.

``scripts/sync_vendored.py`` (run by ``make sync-vendored``) is the only supported way to
refresh ``services/lumogis-graph/models/{webhook,capability}.py`` and
``services/lumogis-graph/quality/{entity_constraints,edge_quality,deduplication}.py``
from their canonical copies under ``orchestrator/``. This test imports the generator's
``expected_text`` so the gate and the generator cannot disagree. If it fails, run from
the **repository root**::

    make sync-vendored

and commit both canonical and vendored files together.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

# orchestrator/tests/ -> repo root is parents[2]
_REPO_ROOT = Path(__file__).resolve().parents[2]
_GRAPH_TREE = _REPO_ROOT / "services" / "lumogis-graph"
_SCRIPT = _REPO_ROOT / "scripts" / "sync_vendored.py"


def _load_generator():
    if not _SCRIPT.is_file():
        pytest.fail(f"missing {_SCRIPT}: the vendoring generator must ship with the checkout")
    spec = importlib.util.spec_from_file_location("sync_vendored", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pairs() -> list[tuple[str, str]]:
    # Collection must work without the graph tree; the test itself skips then.
    if not _SCRIPT.is_file():
        return []
    return list(_load_generator().VENDORED)


def _pair_id(pair: tuple[str, str]) -> str:
    dst = Path(pair[1])
    return f"{dst.parent.name}/{dst.stem}"


@pytest.mark.parametrize("pair", _pairs(), ids=_pair_id)
def test_vendored_file_matches_canonical(pair: tuple[str, str]) -> None:
    """No-op skip on AGPL-shaped trees where ``lumogis-graph`` is omitted from export."""
    if not _GRAPH_TREE.is_dir():
        pytest.skip(
            "services/lumogis-graph not present "
            "(omitted from some checkouts/export trees by policy)."
        )
    gen = _load_generator()
    src, dst = pair
    assert (_REPO_ROOT / src).is_file(), f"missing {src}"
    assert (_REPO_ROOT / dst).is_file(), f"missing {dst}"
    expected = gen.expected_text(_REPO_ROOT, src, dst)
    actual = (_REPO_ROOT / dst).read_text(encoding="utf-8")
    assert actual == expected, (
        f"Vendored copy out of sync: {dst}\n"
        f"Run `make sync-vendored` from the repo root, then commit both files: {src} and {dst}."
    )


def test_script_exists_when_graph_tree_present() -> None:
    if _GRAPH_TREE.is_dir():
        assert _SCRIPT.is_file(), f"{_SCRIPT} is missing while services/lumogis-graph exists"


def _tmp_repo(tmp_path: Path, src_text: str, dst: str, src: str = "orchestrator/services/x.py"):
    (tmp_path / src).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / src).write_text(src_text, encoding="utf-8")
    return _load_generator().expected_text(tmp_path, src, dst)


_QUALITY_DST = "services/lumogis-graph/quality/x.py"


def test_quality_rewrite_leaves_other_services_imports(tmp_path: Path) -> None:
    src = (
        "# SPDX-License-Identifier: AGPL-3.0-only\n"
        "# Copyright (C) 2026 Proptagon Pty Ltd\n"
        "from services.entity_merge import merge_entities\n"
    )
    assert "from services.entity_merge import merge_entities" in _tmp_repo(
        tmp_path, src, _QUALITY_DST
    )


def test_quality_rewrite_touches_imports_only() -> None:
    gen = _load_generator()
    edge = gen.expected_text(
        _REPO_ROOT,
        "orchestrator/services/edge_quality.py",
        "services/lumogis-graph/quality/edge_quality.py",
    )
    assert "from quality.entity_constraints import check_orphan_entities" in edge
    assert "from quality.deduplication import run_deduplication_job" in edge
    assert "from services.entity_constraints" not in edge
    assert "from services.deduplication" not in edge


def test_quality_rewrite_never_touches_prose(tmp_path: Path) -> None:
    src = (
        "# SPDX-License-Identifier: AGPL-3.0-only\n"
        "# Copyright (C) 2026 Proptagon Pty Ltd\n"
        '"""See services.deduplication for details."""\n'
        "# a comment about services.deduplication\n"
        "def f():\n"
        "    from services.deduplication import x\n"
    )
    out = _tmp_repo(tmp_path, src, _QUALITY_DST).splitlines()
    assert '"""See services.deduplication for details."""' in out
    assert "# a comment about services.deduplication" in out
    assert "    from quality.deduplication import x" in out


def test_models_are_not_rewritten(tmp_path: Path) -> None:
    lines = [
        "# SPDX-License-Identifier: AGPL-3.0-only\n",
        "# Copyright (C) 2026 Proptagon Pty Ltd\n",
        "from services.deduplication import x\n",
        "y = 1\n",
    ]
    out = _tmp_repo(
        tmp_path, "".join(lines), "services/lumogis-graph/models/x.py", "orchestrator/models/x.py"
    )
    assert out == (
        "".join(lines[:2])
        + "# VENDORED FROM orchestrator/models/x.py — DO NOT EDIT BY HAND.\n"
        + "# Run `make sync-vendored` after changing the canonical Core copy.\n"
        + "".join(lines[2:])
    )


def test_check_mode_reports_a_stale_twin(tmp_path: Path) -> None:
    gen = _load_generator()
    src = "orchestrator/models/webhook.py"
    dst = "services/lumogis-graph/models/webhook.py"
    (tmp_path / src).parent.mkdir(parents=True)
    (tmp_path / dst).parent.mkdir(parents=True)
    (tmp_path / src).write_text(
        "# SPDX-License-Identifier: AGPL-3.0-only\n# c\nx = 1\n", encoding="utf-8"
    )
    original = gen.VENDORED
    gen.VENDORED = ((src, dst),)
    try:
        assert gen.main([], repo_root=tmp_path) == 0
        assert gen.main(["--check"], repo_root=tmp_path) == 0
        good = (tmp_path / dst).read_text(encoding="utf-8")
        (tmp_path / dst).write_text(good + "#", encoding="utf-8")
        assert gen.main(["--check"], repo_root=tmp_path) == 1
        assert (tmp_path / dst).read_text(encoding="utf-8") == good + "#"  # --check wrote nothing
        assert gen.main([], repo_root=tmp_path) == 0
        assert (tmp_path / dst).read_text(encoding="utf-8") == good
    finally:
        gen.VENDORED = original


@pytest.mark.parametrize(
    "src_text",
    [
        "# SPDX-License-Identifier: AGPL-3.0-only\n",
        "# Copyright (C) 2026 Proptagon Pty Ltd\n# SPDX-License-Identifier: AGPL-3.0-only\n",
        "# SPDX-License-Identifier: AGPL-3.0-only\n# c\nimport services.deduplication\n",
    ],
    ids=["one-line", "no-spdx-first", "bare-import"],
)
def test_generator_rejects_bad_sources(tmp_path: Path, src_text: str) -> None:
    with pytest.raises(ValueError):
        _tmp_repo(tmp_path, src_text, _QUALITY_DST)
