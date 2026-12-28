// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1082 — keeps arbitrary type sizes (`text-[13px]`, `text-[0.7rem]`) off the app. The e2e
// type-scale report only sees `#lumogis-main`, never the sidebar, the phone tab bar or /chat,
// so this source check is the guard for those. Each size below is deliberate; `em` sizes
// (`text-[0.85em]`, inline code) are relative and out of scope.

import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { SRC_DIR, stripComments, walkSourceFiles } from "../helpers/sourceFiles";

const ARBITRARY = /text-\[[0-9.]+(?:px|rem)\]/g;

// `file class` pairs. Add one only with a reason.
const ARBITRARY_SIZE_ALLOWED = new Set<string>([
  "features/chat/ModelChip.tsx text-[16px]", // the invisible select: iOS zooms under 16 px
  "components/ui/button.tsx text-[0.8rem]", // shadcn sm button
  "components/ui/toggle.tsx text-[0.8rem]", // shadcn sm toggle
]);

function found(): string[] {
  const out: string[] = [];
  for (const file of walkSourceFiles(SRC_DIR)) {
    if (!file.endsWith(".tsx")) continue;
    const rel = path.relative(SRC_DIR, file).split(path.sep).join("/");
    for (const m of stripComments(readFileSync(file, "utf8")).matchAll(ARBITRARY)) out.push(`${rel} ${m[0]}`);
  }
  return [...new Set(out)].sort();
}

describe("arbitrary type sizes", () => {
  it("every text-[Npx|Nrem] is on the allowlist", () => {
    expect(found().filter((f) => !ARBITRARY_SIZE_ALLOWED.has(f))).toEqual([]);
  });

  it("the allowlist has no stale entry", () => {
    const now = found();
    expect([...ARBITRARY_SIZE_ALLOWED].filter((f) => !now.includes(f))).toEqual([]);
  });
});
