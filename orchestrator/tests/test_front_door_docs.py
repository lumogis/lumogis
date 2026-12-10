# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1070 — the files a visitor reads first agree with the code.

Each check is a function over text that returns a list of problems, so the planted-drift
cases at the end can show that it fails on the mistakes it exists to catch.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import pkgutil
import re
import textwrap
import unicodedata
from pathlib import Path

import ports
import pytest
from events import Event
from features import FeatureFlag
from models.actions import ActionSpec
from models.signals import Signal
from models.tool_spec import ToolSpec
from ports.vector_store import VectorStore
from signals.feed_monitor import SourceConfig
from tests._public_tree import REPO
from tests._public_tree import is_dropped
from tests._public_tree import shipped_markdown
from tests._public_tree import strip_entries
from tests._public_tree import template

import config

CORE_PACKAGES = frozenset(
    "config ports models events hooks actions services adapters plugins signals features".split()
)
# Modules the guides tell the reader to create. Listed one by one, never by pattern.
EXAMPLE_MODULES = frozenset(
    {"adapters.log_extractor", "adapters.my_store", "adapters.epub_extractor"}
)
SPEC_CLASSES = {c.__name__: c for c in (ToolSpec, ActionSpec, Signal, SourceConfig, FeatureFlag)}
CHATS_GUIDE = REPO / "docs" / "guides" / "what-lumogis-knows.md"
ANCHOR_TARGETS = (REPO / "CONTRIBUTING.md", CHATS_GUIDE)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------- SECURITY.md


def security_version_problems(text: str) -> list[str]:
    problems = [f"names a version series: {m}" for m in re.findall(r"\b\d+\.\d+\.x\b", text)]
    if re.search(r"\d+\.\d+[^\n|]*\(current\)", text):
        problems.append("calls a version current")
    return problems


def test_security_policy_has_one_root_copy():
    assert not (REPO / ".github" / "SECURITY.md").exists()
    assert security_version_problems(_read(REPO / "SECURITY.md")) == []


# ---------------------------------------------------------------- ports table


def port_protocols() -> dict[str, type]:
    found: dict[str, type] = {}
    for info in pkgutil.iter_modules(ports.__path__):
        module = importlib.import_module(f"ports.{info.name}")
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if getattr(cls, "_is_protocol", False) and cls.__module__ == module.__name__:
                found[name] = cls
    return found


def protocol_members(cls: type) -> set[str]:
    """Public methods, properties and annotated attributes declared on the Protocol."""
    declared = {
        name
        for name, value in vars(cls).items()
        if (callable(value) or isinstance(value, property)) and not name.startswith("_")
    }
    annotated = vars(cls).get("__annotations__", {})
    return declared | {name for name in annotated if not name.startswith("_")}


def _table_under(markdown: str, heading: str, first_column: str) -> list[list[str]] | None:
    """Body rows of the first table under ``heading`` whose first header cell matches."""
    lines = markdown.split("\n")
    if heading not in lines:
        return None
    rows: list[list[str]] = []
    in_table = False
    for line in lines[lines.index(heading) + 1 :]:
        if line.startswith("#"):
            break
        if not line.startswith("|"):
            if in_table:
                break
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not in_table:
            if cells[0] != first_column:
                return None
            in_table = True
        elif not set(cells[0]) <= set("-: "):
            rows.append(cells)
    return rows or None


def ports_table_problems(markdown: str) -> list[str]:
    rows = _table_under(markdown, "## Ports and the config factory", "Port")
    if rows is None:
        return ["ports table not found"]
    protocols = port_protocols()
    problems: list[str] = []
    listed: dict[str, set[str]] = {}
    for row in rows:
        name, cell = row[0].strip("`"), row[1]
        spans = re.findall(r"`([^`]*)`", cell)
        if not all(s.isidentifier() for s in spans) or re.sub(r"`[^`]*`|[,\s]", "", cell):
            problems.append(f"{name}: the Methods cell holds backticked names only")
        listed[name] = set(spans)
    if set(listed) != set(protocols):
        problems.append(f"ports differ: {sorted(set(listed) ^ set(protocols))}")
    for name in set(listed) & set(protocols):
        expected = protocol_members(protocols[name])
        if listed[name] != expected:
            problems.append(f"{name}: expected {sorted(expected)}, got {sorted(listed[name])}")
    return problems


def test_architecture_ports_table_matches_protocols():
    assert ports_table_problems(_read(REPO / "ARCHITECTURE.md")) == []


# ---------------------------------------------------------------- Python examples


def python_blocks(markdown: str) -> list[str]:
    pattern = re.compile(r"^([ \t]*)```python[ \t]*\n(.*?)^\1```", re.M | re.S)
    return [textwrap.dedent(m.group(2)) for m in pattern.finditer(markdown)]


def _example_files() -> list[Path]:
    return [
        *sorted((REPO / "docs" / "extending").glob("*.md")),
        REPO / "ARCHITECTURE.md",
        template("CONTRIBUTING-BEGINNERS.md"),
    ]


def _examples() -> list[tuple[str, str]]:
    return [
        (f"{path.name} block {n}", block)
        for path in _example_files()
        for n, block in enumerate(python_blocks(_read(path)), 1)
    ]


def parse_problems(source: str) -> list[str]:
    try:
        ast.parse(source)
    except SyntaxError as exc:
        return [f"does not parse: line {exc.lineno}: {exc.msg}"]
    return []


def import_problems(source: str) -> list[str]:
    problems: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            module = node.module
            if module.split(".")[0] not in CORE_PACKAGES or module in EXAMPLE_MODULES:
                continue
            try:
                imported = importlib.import_module(module)
            except ImportError as exc:
                problems.append(f"cannot import {module}: {exc}")
                continue
            for alias in node.names:
                if not hasattr(imported, alias.name):
                    problems.append(f"{module} has no {alias.name}")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner = {"config": config, "Event": Event}.get(node.value.id)
            if owner is not None and not hasattr(owner, node.attr):
                problems.append(f"{node.value.id}.{node.attr} does not exist")
    return problems


def _name_of(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _spec_call_problems(call: ast.Call) -> list[str]:
    name = _name_of(call.func)
    cls = SPEC_CLASSES.get(name)
    if cls is None:
        return []
    fields = dataclasses.fields(cls)
    given = {k.arg for k in call.keywords}
    problems = []
    if call.args or None in given:
        problems.append(f"{name}: pass keyword arguments only")
    unknown = given - {f.name for f in fields} - {None}
    required = {
        f.name
        for f in fields
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
    }
    if unknown:
        problems.append(f"{name}: no such field {sorted(unknown)}")
    if required - given:
        problems.append(f"{name}: missing {sorted(required - given)}")
    return problems


def _ast_params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[tuple[str, str]]:
    a = fn.args
    out = [(p.arg, "POSITIONAL_ONLY") for p in a.posonlyargs]
    out += [(p.arg, "POSITIONAL_OR_KEYWORD") for p in a.args]
    out += [(a.vararg.arg, "VAR_POSITIONAL")] if a.vararg else []
    out += [(p.arg, "KEYWORD_ONLY") for p in a.kwonlyargs]
    out += [(a.kwarg.arg, "VAR_KEYWORD")] if a.kwarg else []
    return out


def _protocol_class_problems(node: ast.ClassDef, lines: list[str]) -> list[str]:
    protocols = port_protocols()
    bases = [_name_of(b) for b in node.bases if _name_of(b) in protocols]
    if not bases or "# fragment" in lines[node.lineno - 1]:
        return []
    methods = {
        n.name: n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    attributes = {_name_of(n.target) for n in node.body if isinstance(n, ast.AnnAssign)}
    attributes |= {_name_of(t) for n in node.body if isinstance(n, ast.Assign) for t in n.targets}
    problems = []
    for base in bases:
        protocol = protocols[base]
        missing = protocol_members(protocol) - set(methods) - attributes
        if missing:
            problems.append(f"{node.name}: lacks {base} members {sorted(missing)}")
        for member in protocol_members(protocol) & set(methods):
            real = vars(protocol).get(member)
            real = real.fget if isinstance(real, property) else real
            if not callable(real):
                continue
            expected = [(p.name, p.kind.name) for p in inspect.signature(real).parameters.values()]
            if _ast_params(methods[member]) != expected:
                problems.append(f"{node.name}.{member}: parameters differ from {base}")
    return problems


def ingested_event_keywords() -> set[str]:
    """Keywords Core passes with DOCUMENT_INGESTED, read from the ingest service."""
    tree = ast.parse(_read(REPO / "orchestrator" / "services" / "ingest.py"))
    calls = [
        {k.arg for k in node.keywords if k.arg}
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _name_of(node.func) == "fire_background"
        and node.args
        and _name_of(node.args[0]) == "DOCUMENT_INGESTED"
    ]
    assert calls, "services/ingest.py no longer fires DOCUMENT_INGESTED"
    return set.intersection(*calls)


def _callback_problems(call: ast.Call, functions: dict[str, ast.FunctionDef]) -> list[str]:
    if _name_of(call.func) != "register" or len(call.args) != 2:
        return []
    if _name_of(call.args[0]) != "DOCUMENT_INGESTED":
        return []
    fn = functions.get(_name_of(call.args[1]))
    if fn is None:
        return ["DOCUMENT_INGESTED callback is not defined in the same block"]
    a = fn.args
    sent = ingested_event_keywords()
    positional = [p.arg for p in a.args]
    required = set(positional[: len(positional) - len(a.defaults)])
    required |= {p.arg for p, d in zip(a.kwonlyargs, a.kw_defaults) if d is None}
    accepted = set(positional) | {p.arg for p in a.kwonlyargs}
    problems = []
    if a.posonlyargs or a.vararg or required - sent:
        problems.append(f"{fn.name}: needs {sorted(required - sent)}, which Core does not send")
    if a.kwarg is None and sent - accepted:
        problems.append(f"{fn.name}: no **kwargs and does not accept {sorted(sent - accepted)}")
    return problems


def shape_problems(source: str) -> list[str]:
    tree = ast.parse(source)
    lines = source.split("\n")
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            problems += _spec_call_problems(node)
            problems += _callback_problems(node, functions)
            if _name_of(node.func) == "extractor":
                for arg in node.args:
                    value = getattr(arg, "value", None)
                    if not (isinstance(value, str) and value.startswith(".") and value.islower()):
                        problems.append(f"extractor({value!r}): use a lower-case dotted extension")
        elif isinstance(node, ast.ClassDef):
            problems += _protocol_class_problems(node, lines)
    return problems


def test_extension_guide_python_examples_parse():
    names = {p.name for p in _example_files() if python_blocks(_read(p))}
    assert {"extractors.md", "code-extensions.md", "ARCHITECTURE.md"} <= names
    assert [(where, p) for where, src in _examples() for p in parse_problems(src)] == []


def test_extension_guide_core_imports_resolve():
    assert [(where, p) for where, src in _examples() for p in import_problems(src)] == []


def test_extension_guide_call_shapes_match_code():
    assert [(where, p) for where, src in _examples() for p in shape_problems(src)] == []


# ---------------------------------------------------------------- field tables


def guide_table_problems(markdown: str) -> list[str]:
    expectations = (
        ("### Chat tools", "Field", {f.name for f in dataclasses.fields(ToolSpec)}),
        ("### Storage and model backends", "Method", protocol_members(VectorStore)),
    )
    problems = []
    for heading, column, expected in expectations:
        rows = _table_under(markdown, heading, column)
        if rows is None:
            problems.append(f"no {column} table under {heading}")
            continue
        listed = {row[0].strip("`") for row in rows}
        if listed != expected:
            problems.append(f"{heading}: differs by {sorted(listed ^ expected)}")
    return problems


def test_guides_list_real_fields():
    assert guide_table_problems(_read(REPO / "docs" / "extending" / "code-extensions.md")) == []


# ---------------------------------------------------------------- anchors


def github_slug(heading: str) -> str:
    """The anchor GitHub gives a heading (same rule as the Web docs check)."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = re.sub(r"[`*]", "", re.sub(r"<[^>]*>", "", text)).strip().lower()
    kept = (
        c
        for c in text
        if c in "- " or unicodedata.category(c)[0] in "LNM" or unicodedata.category(c) == "Pc"
    )
    return "".join(kept).replace(" ", "-")


def _prose(markdown: str) -> str:
    return re.sub(r"^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$", "", markdown, flags=re.M | re.S)


def anchors_of(markdown: str) -> set[str]:
    seen: dict[str, int] = {}
    out: set[str] = set()
    for heading in re.findall(r"^#{1,6}\s+(.*?)\s*#*\s*$", _prose(markdown), re.M):
        slug = github_slug(heading)
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        out.add(slug if n == 0 else f"{slug}-{n}")
    return out


def anchor_problems(
    markdown: str, own: Path, base: Path, targets: dict[Path, str]
) -> tuple[int, list[str]]:
    """``(links checked, problems)`` for links into one of ``targets``."""
    checked, problems = 0, []
    for path, anchor in re.findall(r"\]\(\s*([^)\s#]*)#([^)\s]+)\s*\)", _prose(markdown)):
        if re.match(r"[a-z]+:", path):
            continue
        resolved = (base / path).resolve() if path else own.resolve()
        for target, body in targets.items():
            if resolved == target.resolve():
                checked += 1
                if anchor not in anchors_of(body):
                    problems.append(f"{own.name}: no heading for {path}#{anchor}")
    return checked, problems


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("Sign-in", "sign-in"),
        (
            "Lumogis did not start: a data folder does not look right",
            "lumogis-did-not-start-a-data-folder-does-not-look-right",
        ),
        ("Lumogis Web doesn't open", "lumogis-web-doesnt-open"),
        (
            "`ping()` failure on startup — Qdrant or Postgres unreachable",
            "ping-failure-on-startup--qdrant-or-postgres-unreachable",
        ),
        ("A bigger chat model (optional)", "a-bigger-chat-model-optional"),
        ("**Turn on** the [knowledge graph](x.md)", "turn-on-the-knowledge-graph"),
    ],
)
def test_github_slug_matches_the_web_docs_check(heading, slug):
    assert github_slug(heading) == slug


def test_moved_anchors_resolve():
    targets = {path: _read(path) for path in ANCHOR_TARGETS}
    total, problems = 0, []
    for path, base in shipped_markdown():
        checked, found = anchor_problems(_read(path), path, base, targets)
        total += checked
        problems += found
    assert total > 0
    assert problems == []


# ---------------------------------------------------------------- pages and commands


def test_new_pages_ship():
    entries = strip_entries()
    for rel in (
        "docs/extending/extractors.md",
        "docs/extending/code-extensions.md",
        "docs/development/testing.md",
        "SECURITY.md",
        ".github/ISSUE_TEMPLATE/config.yml",
    ):
        assert (REPO / rel).is_file(), rel
        assert not is_dropped(rel, entries), rel


def public_make_targets() -> set[str]:
    """Rules of the root Makefile only; included files do not count."""
    names: set[str] = set()
    for line in _read(REPO / "Makefile").split("\n"):
        m = re.match(r"^([A-Za-z0-9_.-]+(?:[ \t]+[A-Za-z0-9_.-]+)*)[ \t]*:(?!=)", line)
        if m:
            names.update(m.group(1).split())
    return names


def cited_make_targets(markdown: str) -> set[str]:
    """``make <target>`` in shell blocks and inline code; prose is not read."""
    fence = r"^[ \t]*```(?:bash|sh|shell)[ \t]*\n(.*?)^[ \t]*```"
    code = re.findall(fence, markdown, re.M | re.S)
    code += re.findall(r"`([^`\n]+)`", _prose(markdown))
    return {t for c in code for t in re.findall(r"\bmake[ \t]+([a-z0-9][\w.-]*)", c)}


def make_target_problems(markdown: str) -> list[str]:
    return [
        f"make {t} is not in the Makefile"
        for t in sorted(cited_make_targets(markdown) - public_make_targets())
    ]


def test_contributor_docs_cite_real_make_targets():
    files = [
        REPO / "CONTRIBUTING.md",
        REPO / "docs" / "development" / "testing.md",
        template("AGENTS.md"),
        template("CONTRIBUTING-BEGINNERS.md"),
        template("EVALUATION.md"),
    ]
    assert any(cited_make_targets(_read(p)) for p in files)
    assert [(p.name, x) for p in files for x in make_target_problems(_read(p))] == []


# ---------------------------------------------------------------- chat retention


def chat_retention_problems(guide: str) -> list[str]:
    if "\n## Your chats\n" not in guide:
        return ["no '## Your chats' section"]
    section = guide.split("\n## Your chats\n", 1)[1].split("\n## ", 1)[0]
    facts = (
        "A **Temporary chat** is not saved",
        "without a chat id is not saved",
        "Deleting or un-sharing a document later does not change answers already saved",
        "Every earlier version of a message is kept",
        "removes its messages, its summary",
        "Deleting a member does not yet remove their chats",
    )
    return [f"missing: {fact}" for fact in facts if fact not in section]


def test_chat_retention_facts_kept():
    assert chat_retention_problems(_read(CHATS_GUIDE)) == []
    assert "docs/guides/what-lumogis-knows.md#your-chats" in _read(REPO / "SECURITY.md")


# ---------------------------------------------------------------- planted drift


def _anchor_case(source: str) -> list[str]:
    target = REPO / "CONTRIBUTING.md"
    return anchor_problems(source, REPO / "README.md", REPO, {target: "# Contributing\n"})[1]


@pytest.mark.parametrize(
    ("check", "bad", "problem"),
    [
        (security_version_problems, "| 0.3.x (current) | Yes |", "names a version series"),
        (
            ports_table_problems,
            "## Ports and the config factory\n\n| Port | Methods |\n|---|---|\n"
            "| `SignalSource` | `poll` |\n",
            "SignalSource: expected ['ping', 'poll'], got ['poll']",
        ),
        (
            ports_table_problems,
            "## Ports and the config factory\n\n| Port | Methods |\n|---|---|\n"
            "| `Reranker` | `rerank(query, limit)` |\n",
            "backticked names only",
        ),
        (import_problems, "from config import get_signal_sources", "has no get_signal_sources"),
        (shape_problems, 'ToolSpec(name="x", mode="ask")', "no such field ['mode']"),
        (shape_problems, 'ToolSpec(name="x")', "missing ["),
        (shape_problems, 'FeatureFlag(key="X", owner="y")', "no such field ['owner']"),
        (
            shape_problems,
            "class S(VectorStore):\n"
            + "".join(
                f"    def {m}(self): ...\n" for m in ("upsert", "search", "delete", "count", "ping")
            ),
            "lacks VectorStore members",
        ),
        (
            shape_problems,
            "class S(Reranker):\n    def rerank(self, query): ...\n",
            "parameters differ from Reranker",
        ),
        (
            shape_problems,
            "def cb(doc_id, path, chunks): ...\nregister(Event.DOCUMENT_INGESTED, cb)",
            "which Core does not send",
        ),
        (
            shape_problems,
            "def cb(file_path): ...\nregister(Event.DOCUMENT_INGESTED, cb)",
            "no **kwargs",
        ),
        (shape_problems, '@extractor("EPUB")\ndef f(path): ...', "lower-case dotted extension"),
        (
            guide_table_problems,
            "### Chat tools\n\n| Field | Meaning |\n|---|---|\n| `input_schema` | x |\n",
            "'input_schema'",
        ),
        (
            _anchor_case,
            "[x](CONTRIBUTING.md#how-to-write-a-new-extractor)",
            "no heading for CONTRIBUTING.md#how-to-write-a-new-extractor",
        ),
        (make_target_problems, "Run `make adr-check`.", "make adr-check is not in the Makefile"),
        (
            chat_retention_problems,
            "x\n## Your chats\n\nTemporary chat, version.\n",
            "missing: Deleting or un-sharing",
        ),
    ],
)
def test_checks_catch_planted_drift(check, bad, problem):
    found = check(bad)
    assert any(problem in x for x in found), f"{check.__name__} gave {found} for {bad!r}"
