// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Ratchet (LUM-993): from Pass 1 on, new code opens dialogs only through
// src/components/ui/dialog and ui/alert-dialog. The files below still use a
// hand-made dialog, a native <dialog>, window.confirm or div.lumogis-modal; plan B
// moves them over and shrinks this list. Any other file that adds one fails.
// When you move a file over, delete it from the list (the stale check enforces it).

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { stripComments } from "../helpers/sourceFiles";

const SRC = resolve(__dirname, "../../src");

// Empty since LUM-1016 Pass 3 (useConfirm replaced the native boxes).
const ALLOWED = new Set<string>([]);

const PATTERN = /role=\{?["']dialog["']|<dialog[\s>]|(?:window|globalThis|self)\.confirm\s*\(|(?<![\w.$])confirm\s*\((?!\s*\{)|lumogis-modal/;

export function offenders(files: Record<string, string>): string[] {
  return Object.entries(files)
    .filter(([path, text]) => !path.startsWith("components/ui/") && PATTERN.test(stripComments(text)))
    .map(([path]) => path)
    .sort();
}

// Own walker, older than tests/helpers/sourceFiles.ts `walkSourceFiles` (pageBodyRatchet has a
// twin). Cosmetic duplication: switch both to the shared helper when next touched (LUM-1016).
function sources(dir: string, out: Record<string, string> = {}): Record<string, string> {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) sources(full, out);
    else if (/\.(tsx?|jsx?)$/.test(name)) out[relative(SRC, full).split("\\").join("/")] = readFileSync(full, "utf8");
  }
  return out;
}

describe("dialog ratchet", () => {
  const found = offenders(sources(SRC));

  it("no new file opens a hand-made dialog (use ui/dialog or ui/alert-dialog)", () => {
    expect(found.filter((f) => !ALLOWED.has(f))).toEqual([]);
  });

  it("the allowlist has no stale entries (remove a file once it is moved over)", () => {
    expect([...ALLOWED].filter((f) => !found.includes(f))).toEqual([]);
  });

  it("catches each pattern (the check can fail)", () => {
    expect(
      offenders({
        "features/x/A.tsx": '<div role="dialog">',
        "features/x/B.tsx": "<dialog open>",
        "features/x/C.tsx": "if (window.confirm('Sure?'))",
        "features/x/D.tsx": '<div className="lumogis-modal">',
        "features/x/E.tsx": "<Dialog open>",
        "features/x/F.tsx": "if (globalThis.confirm('Sure?'))",
        "features/x/G.tsx": "if (!confirm('Sure?'))",
        "features/x/H.tsx": "const ok = await confirm({ title: 'x' }); doConfirm(); useConfirm(); confirmLeaveTemporary();",
        "components/ui/dialog.tsx": '<div role="dialog">',
      }),
    ).toEqual([
      "features/x/A.tsx",
      "features/x/B.tsx",
      "features/x/C.tsx",
      "features/x/D.tsx",
      "features/x/F.tsx",
      "features/x/G.tsx",
    ]);
  });
});
