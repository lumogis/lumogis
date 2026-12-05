// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Ratchet (LUM-993 plan B): page bodies are built from the shared components.
// The files below still use an inline style={{…}}, a raw <button> or
// window.confirm; each pass of plan B moves some over and deletes them here.
// Any other file under src/features that adds one fails. When you move a file
// over, delete it from the list (the stale check enforces it). Plan B Pass 8
// ends with an empty list.

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { stripComments } from "../helpers/sourceFiles";

const SRC = resolve(__dirname, "../../src");

// Empty since LUM-1016 Pass 3 (useConfirm replaced the native boxes).
const ALLOWED = new Set<string>([]);

const PATTERN = /style=\{\{|<button[\s>]|(?:window|globalThis|self)\.confirm\s*\(|(?<![\w.$])confirm\s*\((?!\s*\{)/;

export function offenders(files: Record<string, string>): string[] {
  return Object.entries(files)
    .filter(([path, text]) => path.startsWith("features/") && path.endsWith(".tsx") && PATTERN.test(stripComments(text)))
    .map(([path]) => path)
    .sort();
}

function sources(dir: string, out: Record<string, string> = {}): Record<string, string> {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) sources(full, out);
    else if (/\.(tsx?|jsx?)$/.test(name)) out[relative(SRC, full).split("\\").join("/")] = readFileSync(full, "utf8");
  }
  return out;
}

describe("page body ratchet", () => {
  const found = offenders(sources(SRC));

  it("no new page body uses inline styles, raw buttons or window.confirm", () => {
    expect(found.filter((f) => !ALLOWED.has(f))).toEqual([]);
  });

  it("the allowlist has no stale entries (remove a file once it is moved over)", () => {
    expect([...ALLOWED].filter((f) => !found.includes(f))).toEqual([]);
  });

  it("catches each pattern (the check can fail)", () => {
    expect(
      offenders({
        "features/x/A.tsx": '<div style={{ color: "red" }}>',
        "features/x/B.tsx": '<button type="button">',
        "features/x/C.tsx": "if (window.confirm('Sure?'))",
        "features/x/D.tsx": '<Button type="button">',
        "features/x/E.tsx": "if (globalThis.confirm('Sure?'))",
        "features/x/F.tsx": "if (!confirm('Sure?'))",
        "features/x/G.tsx": "const ok = await confirm({ title: 'x' }); doConfirm(); useConfirm(); confirmLeaveTemporary();",
        "components/ui/button.tsx": "<button>",
      }),
    ).toEqual(["features/x/A.tsx", "features/x/B.tsx", "features/x/C.tsx", "features/x/E.tsx", "features/x/F.tsx"]);
  });

  // LUM-988: the QR code is built from booleans into an svg path; nothing in the app injects HTML.
  it("no source file uses dangerouslySetInnerHTML outside a comment", () => {
    const hits = Object.entries(sources(SRC))
      .filter(([, text]) => /dangerouslySetInnerHTML/.test(stripComments(text)))
      .map(([path]) => path);
    expect(hits).toEqual([]);
  });
});
