# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Checks that a tree is fit to be published. Needs PyYAML for the runner check.

Usage: python3 scripts/check_public_tree.py [--only GATE]... [DIR]

Gates: licence (licence text, notice and SPDX headers), folders (every path in a guarded
folder is listed in public-tree-paths.txt next to this file, and no licence that may not
ship), runners (GitHub-hosted only) and links (relative Markdown links resolve, no tracker
addresses, tracker IDs only in ADRs and code). Exit 0 or 1, one line per finding.
"""

import argparse
import bisect
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.parse

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", "venv", ".venv"}
PATH_LIST = pathlib.Path(__file__).resolve().parent / "public-tree-paths.txt"


def listed_files(root):
    """Sorted relative posix paths of the files to check. In a git working copy these are what
    git tracks or would add, so ignored trees (node_modules, .venv) are not read; anywhere
    else, everything outside .git."""
    if (root / ".git").exists():
        cmd = ["git", "-C", str(root), "ls-files", "-z"]
        cmd += ["--cached", "--others", "--exclude-standard"]
        out = subprocess.run(cmd, stdout=subprocess.PIPE, check=True).stdout
        return sorted({os.fsdecode(n) for n in out.split(b"\0") if n})

    def unreadable(exc):
        raise exc  # a directory that cannot be listed cannot be cleared

    found = []
    for base, dirs, files in os.walk(root, onerror=unreadable):
        dirs[:] = [d for d in dirs if d != ".git"]
        found += [pathlib.Path(base, n).relative_to(root).as_posix() for n in files]
    return sorted(found)


def tree_files(root, skip=frozenset()):
    """(path, relative posix path) of every regular file outside the skipped directories."""
    for rel in listed_files(root):
        f = root / rel
        if skip.isdisjoint(rel.split("/")) and f.is_file() and not f.is_symlink():
            yield f, rel


# ---------- licence ----------
_OR_LATER = r"(?:AGPL|GPL)-3\.0-or-later"
SPDX_HEADER_RE = re.compile(
    rf"^\s*(?:#\s*|//\s*|--\s*)SPDX-License-Identifier:\s*{_OR_LATER}".encode()
)
PACKAGE_LICENCE_RE = re.compile(rf'"license"\s*:\s*"{_OR_LATER}"'.encode())
TOML_OR_LATER_RE = re.compile(rf'^\s*license\s*=\s*"?{_OR_LATER}"?\s*$'.encode())
CODE_SUFFIXES = (".py", ".sh", ".sql", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".containerfile")


def check_licence(root):
    # LICENSE is the unmodified FSF AGPLv3 text (so GitHub detects AGPL-3.0);
    # the project copyright and AGPL-3.0-only identifier live in NOTICE.
    licence, notice = root / "LICENSE", root / "NOTICE"
    if not licence.is_file():
        yield "LICENSE missing"
    else:
        first = licence.read_text(encoding="utf-8", errors="replace").split("\n", 1)[0]
        if first.strip() != "GNU AFFERO GENERAL PUBLIC LICENSE":
            yield (
                "LICENSE must be the unmodified GNU AGPLv3 text (first line 'GNU AFFERO "
                "GENERAL PUBLIC LICENSE') — put project notices in NOTICE"
            )
    if not notice.is_file():
        yield "NOTICE missing"
    else:
        text = notice.read_text(encoding="utf-8", errors="replace")
        if not re.search(r"SPDX-License-Identifier:[ \t]*AGPL-3\.0-only", text):
            yield "NOTICE must carry SPDX-License-Identifier: AGPL-3.0-only"
        if re.search(_OR_LATER, text) or re.search(
            r"(?i)at your option|or any later version", text
        ):
            yield "NOTICE must not grant 'any later version' — use v3.0-only wording"

    code_skip = SKIP_DIRS | {"lumogis-data"}
    for f, rel in tree_files(root):
        if f.name == "Dockerfile" or f.suffix in CODE_SUFFIXES:
            if not code_skip.isdisjoint(rel.split("/")):
                continue
            pattern, what = SPDX_HEADER_RE, "SPDX *-or-later comment header"
        elif f.name in ("package.json", "package-lock.json"):
            pattern, what = PACKAGE_LICENCE_RE, "package metadata uses *-or-later"
        elif f.suffix == ".toml":
            pattern, what = TOML_OR_LATER_RE, "TOML licence field uses *-or-later"
        else:
            continue
        data = f.read_bytes()
        if b"-or-later" not in data or b"\0" in data:
            continue
        for n, line in enumerate(data.split(b"\n"), 1):
            if pattern.search(line):
                yield f"{what} in {rel}:{n} — use AGPL-3.0-only"


# ---------- folders and licence markers ----------
# Licences that may ship in an AGPL-3.0-only tree. Anything else is refused, LicenseRef-*
# and UNLICENSED included.
ALLOWED_LICENCES = {
    "AGPL-3.0-only",
    "MIT",
    "ISC",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "0BSD",
}
# Matched anywhere on a line, so no comment style is missed. The captured text is the
# licence expression only; a bare mention with no licence after it (code that searches for
# the header) declares nothing.
_ID = rb"\(*[A-Za-z0-9][\w.+:-]*\)*"
SPDX_RE = re.compile(
    rb"(?i)SPDX-License-Identifier:[ \t\"']*("
    + _ID
    + rb"(?:[ \t]+(?:AND|OR|WITH)[ \t]+"
    + _ID
    + rb")*)"
)
MARKER_RE = re.compile(
    rb"(?i)\b(?:proprietary|all rights reserved|confidential|commercial licen[cs]e"
    rb"|business source licen[cs]e|elastic licen[cs]e|server side public licen[cs]e)\b"
)
LICENCE_NAME_RE = re.compile(r"(?i)(?:licen[cs]e|copying|eula)(?:[.-].*)?$")
TOML_LICENCE_RE = re.compile(
    r"""(?m)^[ \t]*license[ \t]*=[ \t]*(?:\{[^}\n]*\btext[ \t]*=[ \t]*)?["']([^"'\n]*)["']"""
)
HEADER_LINES = 10


def licence_allowed(expr):
    ids = [t for t in re.split(r"[\s()/]+", expr) if t and t not in ("AND", "OR")]
    return bool(ids) and all(t in ALLOWED_LICENCES for t in ids)


def path_list():
    """(published folders, guarded folders, published files, licence files) from PATH_LIST."""
    folders, guarded, files, licences = set(), [], set(), set()
    for line in PATH_LIST.read_text(encoding="utf-8").splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if entry.startswith("licence:"):
            licences.add(entry.removeprefix("licence:"))
        elif entry.endswith("/"):
            folder = entry.removeprefix("guarded:").rstrip("/")
            folders.add(folder)
            if entry.startswith("guarded:"):
                guarded.append(folder)
        else:
            files.add(entry)
    return folders, guarded, files, licences


def check_folders(root):
    folders, guarded, published_files, licence_files = path_list()
    listed = listed_files(root)
    # In a git working copy an entry that holds nothing listed is ignored by git.
    known = None
    if (root / ".git").exists():
        known = {
            "/".join(p[:i]) for p in (n.split("/") for n in listed) for i in range(1, len(p) + 1)
        }
    for folder in guarded:
        path = os.path.join(root, folder)
        if not os.path.isdir(path):
            continue
        for entry in sorted(os.scandir(path), key=lambda e: e.name):
            rel = os.path.normpath(os.path.join(folder, entry.name))
            if rel == ".git" or rel in folders or (known is not None and rel not in known):
                continue
            if entry.is_symlink() or entry.is_dir():
                yield f"unclassified directory: {rel} (publish it or strip it)"
            elif rel not in published_files:
                yield f"unclassified file: {rel} (publish it or strip it)"

    for rel in listed:
        path = os.path.join(root, rel)
        name = os.path.basename(rel)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        if rel != name and LICENCE_NAME_RE.match(name) and rel not in licence_files:
            yield f"unclassified licence file: {rel}"
        with open(path, "rb") as fh:
            data = fh.read()
        for m in SPDX_RE.finditer(data):
            expr = m.group(1).decode("utf-8", "replace")
            if not licence_allowed(expr):
                line = data.count(b"\n", 0, m.start(1)) + 1
                yield f"licence {expr!r} may not ship: {rel}:{line}"
        # Prose may discuss such licences; a header or manifest declares one.
        if not name.lower().endswith(".md"):
            header = b"\n".join(data.split(b"\n", HEADER_LINES)[:HEADER_LINES])
            m = MARKER_RE.search(header)
            if m:
                line = header.count(b"\n", 0, m.start()) + 1
                yield f"proprietary marker in file header: {rel}:{line}"
        declared = []
        if name == "package.json":
            try:
                manifest = json.loads(data)
            except ValueError:
                yield f"unreadable manifest: {rel}"
                continue
            if isinstance(manifest, dict) and "license" in manifest:
                declared.append(str(manifest["license"]))
        elif name in ("Cargo.toml", "pyproject.toml"):
            declared += TOML_LICENCE_RE.findall(data.decode("utf-8", "replace"))
        for d in declared:
            if not licence_allowed(d):
                yield f"licence {d!r} may not ship: {rel}"


# ---------- runners ----------
# A real YAML parser, walked recursively, so every spelling (flow, block at any indent,
# anchors, multi-document) reaches the same check.
HOSTED_RUNNERS = {
    "ubuntu-latest", "ubuntu-24.04", "ubuntu-22.04", "ubuntu-20.04",
    # GitHub-hosted arm64 Linux (free on public repos); the release smoke runs on it (LUM-997).
    "ubuntu-24.04-arm", "ubuntu-22.04-arm",
    "windows-latest", "windows-2025", "windows-2022", "windows-2019",
    "macos-latest", "macos-15", "macos-14", "macos-13",
}  # fmt: skip
# The one expression allowed: a repository may name its own runner in the variable, and
# without the variable the job runs on GitHub's machines. Compared as a whole string.
RUNNER_CHOICE = """${{ fromJSON(vars.CI_RUNNER || '"ubuntu-latest"') }}"""


def labels_of(node):
    """Yield every scalar label under a runs-on value, any shape."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for v in node:
            yield from labels_of(v)
    elif isinstance(node, dict):
        for k, v in node.items():
            if k == "labels":
                yield from labels_of(v)
            elif k == "group":
                # A runner group implies a self-hosted or larger-runner pool,
                # never a plain GitHub-hosted label. Surface it as a failure.
                yield "__runner_group__"


def resolve_matrix(doc, key):
    """The values assigned to `key` under any strategy.matrix in the doc, and what about
    them cannot be read statically."""
    found, problems = [], []

    def rec(n):
        if isinstance(n, dict):
            strategy = n.get("strategy")
            mx = strategy.get("matrix") if isinstance(strategy, dict) else None
            if isinstance(mx, dict):
                if key in mx:
                    found.extend(mx[key] if isinstance(mx[key], list) else [mx[key]])
                inc = mx.get("include", [])
                if not isinstance(inc, list):
                    problems.append(f"matrix include {inc!r} is not a list")
                    inc = []
                for item in inc:
                    if not isinstance(item, dict):
                        problems.append(f"matrix include entry {item!r} is not a mapping")
                    elif key in item:
                        found.append(item[key])
            for v in n.values():
                rec(v)
        elif isinstance(n, list):
            for v in n:
                rec(v)

    rec(doc)
    return found, problems


def runner_findings(node, scope, path):
    # `scope` is the nearest enclosing mapping that carries the runs-on: the job. Matrix
    # resolution is scoped to it, never the whole document, so an unrelated job's static
    # list cannot mask a dynamic matrix in the job actually being checked.
    if isinstance(node, list):
        for v in node:
            yield from runner_findings(v, scope, path)
    if not isinstance(node, dict):
        return
    if "runs-on" in node:
        scope = node
    for k, v in node.items():
        if k != "runs-on":
            yield from runner_findings(v, scope, path)
            continue
        for lab in labels_of(v):
            lab = str(lab).strip()
            if lab == RUNNER_CHOICE:
                continue
            if lab.startswith("${{"):
                mk = re.match(r"\$\{\{\s*matrix\.([\w-]+)\s*\}\}$", lab)
                vals, problems = resolve_matrix(scope, mk.group(1)) if mk else ([], [])
                for problem in problems:
                    yield f"{path}: runs-on {lab!r}: {problem}"
                if not vals:
                    yield f"{path}: runs-on {lab!r} is not statically resolvable"
                    continue
                for value in vals:
                    if not isinstance(value, str) or value.strip().lower() not in HOSTED_RUNNERS:
                        yield (
                            f"{path}: runs-on matrix value {value!r} is not a known "
                            "GitHub-hosted runner"
                        )
            elif lab == "__runner_group__":
                yield (
                    f"{path}: runs-on names a runner `group:` — runner groups are "
                    "self-hosted or larger-runner pools, never GitHub-hosted"
                )
            elif lab.lower() not in HOSTED_RUNNERS:
                yield f"{path}: runs-on label {lab!r} is not a known GitHub-hosted runner"


def check_runners(root):
    gh = root / ".github"
    if not gh.is_dir():
        return
    try:
        import yaml
    except ImportError:
        yield "PyYAML unavailable — cannot verify runs-on labels; refusing to pass"
        return
    for f in sorted([*gh.rglob("*.yml"), *gh.rglob("*.yaml")]):
        try:
            docs = list(yaml.safe_load_all(f.read_text(encoding="utf-8")))
        except Exception as exc:
            yield f"{f}: could not parse as YAML ({exc.__class__.__name__}) — refusing to pass"
            continue
        for doc in docs:
            yield from runner_findings(doc, doc, f)


# ---------- links and tracker references ----------
# A public reader cannot follow a tracker link, and every relative Markdown link must
# resolve inside the tree. Not checked: #anchors; HTML <a href> and <img src> inside
# Markdown. Known limits of reading Markdown with regexes: 4-space indented code is read
# as prose, but a fence indented that way still opens a block; a target with ":" before any
# "/" reads as a URL scheme; link text nested two brackets deep is not matched; a target
# holding ")" needs <...>.
TRACKER_URL_RE = re.compile(rb"(?i)(?<![\w-])linear\.app(?![\w-])")
TRACKER_ID_RE = re.compile(r"\bLUM-[0-9]+\b")
FENCE_RE = re.compile(r"^(?:[ \t]*>)*[ \t]*(`{3,}|~{3,})(.*)$")
# A line that ends the block before it: a code span cannot run across it.
BLOCK_RE = re.compile(r"[ \t]*$|\s*(?:[-*+]|\d+[.)])\s|\s*\||\s{0,3}#{1,6}\s|\s*>|\s*(?:```|~~~)")
HEADING_RE = re.compile(r"\s{0,3}#{1,6}\s")
LINK_RE = re.compile(
    r"!?\[([^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*)\]\(\s*(<[^>\n]*>|[^\s)]+)"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
)
REFDEF_RE = re.compile(r"(?m)^[ ]{0,3}\[(?!\^)[^\]\n]+\]:[ \t]*\n?[ \t]*(<[^>\n]*>|\S+)")
SCHEME_RE = re.compile(r"(?i)[a-z][a-z0-9+.-]*:|//|#")


def blank(chunk):
    """Spaces for everything but newlines, so offsets and line numbers stay valid."""
    return re.sub(r"[^\n]", " ", chunk)


def without_code(text):
    """The text with fenced blocks and inline code spans blanked."""
    lines, fence, quoted = [], None, False
    for line in text.split("\n"):
        m = FENCE_RE.match(line)
        if fence is not None and quoted and not line.lstrip().startswith(">"):
            fence = None  # a fence opened in a blockquote ends with the quote
        if fence is None:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence, quoted = m.group(1), line.lstrip().startswith(">")
                lines.append(" " * len(line))
            else:
                lines.append(line)
        else:
            if (
                m
                and m.group(1)[0] == fence[0]
                and len(m.group(1)) >= len(fence)
                and not m.group(2).strip()
            ):
                fence = None
            lines.append(" " * len(line))
    bounds, offset = [], 0
    for line in lines:
        if BLOCK_RE.match(line):
            bounds.append(offset)
        offset += len(line) + 1
        if HEADING_RE.match(line):
            bounds.append(offset)  # a heading is one line: no span runs past it
    text = "\n".join(lines)
    runs = [m.span() for m in re.finditer(r"`+", text)]
    by_len = {}
    for start, end in runs:
        by_len.setdefault(end - start, []).append(start)
    out, done = [], 0
    for start, end in runs:
        if start < done:
            continue
        slashes = start - len(text[:start].rstrip("\\")) if text[start - 1 : start] == "\\" else 0
        if slashes % 2:
            start += 1  # an escaped backtick is literal text
        size = end - start
        same = by_len.get(size, [])
        i = bisect.bisect_left(same, end)
        b = bisect.bisect_right(bounds, end - 1)
        limit = bounds[b] if b < len(bounds) else len(text) + 1
        if not size or i >= len(same) or same[i] >= limit:
            continue  # no closing run in this block: literal backticks
        close = same[i] + size
        out.append(text[done:start])
        out.append(blank(text[start:close]))
        done = close
    out.append(text[done:])
    return "".join(out)


def link_targets(text, base=0):
    """(offset, target) for inline links and images, including those inside link text."""
    for m in LINK_RE.finditer(text):
        yield base + m.start(2), m.group(2)
        if "](" in m.group(1):
            yield from link_targets(m.group(1), base + m.start(1))


def broken(root_real, md, raw):
    t = raw[1:-1] if raw.startswith("<") else raw
    if SCHEME_RE.match(t):
        return False
    t = t.split("#", 1)[0].split("?", 1)[0]
    if not t:
        return False
    t = urllib.parse.unquote(t)
    base = root_real if t.startswith("/") else str(md.parent)
    try:
        real = os.path.realpath(os.path.join(base, t.lstrip("/")))
        inside = real == root_real or real.startswith(root_real + os.sep)
        return not (os.path.exists(real) and inside)
    except (OSError, ValueError):
        return True


def check_links(root):
    root_real = os.path.realpath(root)
    for f, rel in tree_files(root, SKIP_DIRS):
        try:
            data = f.read_bytes()
        except OSError:
            continue
        if b"linear" in data.lower():
            for n, line in enumerate(data.split(b"\n"), 1):
                if TRACKER_URL_RE.search(line):
                    yield (
                        f"Linear URL in {rel}:{n} (LUM-1068: published files cite tracker IDs, "
                        "not tracker links)"
                    )
        if f.suffix.lower() != ".md":
            continue
        text = data.decode("utf-8", errors="replace")
        if not rel.startswith("docs/decisions/"):
            for n, line in enumerate(text.split("\n"), 1):
                if TRACKER_ID_RE.search(line):
                    yield f"tracker ID in {rel}:{n} (LUM-1068: only ADRs and code may cite LUM-###)"
        prose = without_code(text)
        found = list(link_targets(prose))
        found += [(m.start(1), m.group(1)) for m in REFDEF_RE.finditer(prose)]
        for offset, raw in sorted(found):
            if broken(root_real, f, raw):
                # Never the target itself: it can hold a name that must not be repeated.
                n = prose.count("\n", 0, offset) + 1
                yield f"broken link in {rel}:{n} (LUM-1068)"


GATES = {
    "licence": check_licence,
    "folders": check_folders,
    "runners": check_runners,
    "links": check_links,
}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check that a tree is fit to be published.")
    parser.add_argument("root", nargs="?", default=".", type=pathlib.Path)
    parser.add_argument("--only", action="append", choices=GATES, help="run only this gate")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"not a directory: {args.root}")
    root = args.root.resolve()
    failed = False
    for name in args.only or GATES:
        for finding in GATES[name](root):
            print(f"check-public-tree: {finding}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
