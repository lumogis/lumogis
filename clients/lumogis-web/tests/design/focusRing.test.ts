// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1081 — a focus indicator is drawn at full strength. At half strength no amber ring
// reaches the 3:1 that WCAG 1.4.11 asks for (the Light ring is 2.08:1 at 50 %, 5.07:1 solid),
// and at 11 files the ring is the only indicator a keyboard user gets. So no `ring-ring/NN`,
// no `outline-ring/NN`, and no translucent ring, outline or border on a focus state.
//
// `aria-invalid:ring-destructive/20` is not a focus state (the invalid field's indicator is
// its solid border) and is not matched.

import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { SRC_DIR, stripComments, walkSourceFiles } from "../helpers/sourceFiles";

// (1) any opacity form on the ring colour, under any variant.
const RING_OPACITY = /(?<![\w-])(?:ring|outline)-ring\/[\w.[\]()-]+/g;
// (2) a focus-state variant chain ending in a translucent ring / outline / border colour.
const FOCUS_TRANSLUCENT =
  /(?:^|[\s"'`])(?:[\w-]+:)*focus(?:-visible|-within)?:(?:[\w-]+:)*(?:ring|outline|border)-[a-z]+(?:-[a-z]+)*\/[\w.[\]()-]+/g;

interface Hit {
  file: string;
  line: number;
  text: string;
}

/** Every site in `source` that breaks the rule; a site both patterns match is reported once. */
export function findHits(file: string, source: string): Hit[] {
  const hits = new Map<string, Hit>();
  // Comments go first, keeping line numbers: block comments become blanks, then line comments.
  const blanked = source.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "));
  stripComments(blanked)
    .split("\n")
    .forEach((text, i) => {
      for (const re of [RING_OPACITY, FOCUS_TRANSLUCENT]) {
        for (const m of text.matchAll(re)) {
          // Both patterns end where the opacity ends, so that is the identity of a site.
          const key = `${i}:${m.index! + m[0].length}`;
          const token = m[0].trim().replace(/^["'`]/, "");
          const seen = hits.get(key);
          if (!seen || token.length > seen.text.length) hits.set(key, { file, line: i + 1, text: token });
        }
      }
    });
  return [...hits.values()];
}

const ALLOWLIST = [
  {
    file: "components/ChatComposer.tsx",
    token: "ring-ring/30",
    count: 1,
    reason: "decorative glow; the solid focus-within:border-ring is the indicator",
  },
];

function realFiles(): string[] {
  const css = readdirSync(path.join(SRC_DIR, "design"))
    .filter((n) => n.endsWith(".css"))
    .map((n) => path.join(SRC_DIR, "design", n));
  return [...walkSourceFiles(SRC_DIR), ...css];
}

/** One line per hit: where it is, and the sed command that fixes it. */
export function failureMessage(hits: Hit[]): string {
  return hits
    .map((h) => {
      const utility = h.text.split(":").pop()!;
      const solid = utility.replace(/\/[\w.[\]()-]+$/, "");
      return `${h.file}:${h.line} ${h.text}\n  focus indicators are drawn at full strength (LUM-1081): drop the /NN, e.g. sed -i 's#${utility}#${solid}#g' src/${h.file}`;
    })
    .join("\n");
}

function rel(file: string): string {
  return path.relative(SRC_DIR, file).split(path.sep).join("/");
}

describe("focus indicators are drawn at full strength", () => {
  const all = realFiles().flatMap((f) => findHits(rel(f), readFileSync(f, "utf8")));

  it("no translucent focus ring outside the allowlist", () => {
    const stray = all.filter((h) => !ALLOWLIST.some((a) => a.file === h.file && h.text.includes(a.token)));
    expect(stray, failureMessage(stray)).toEqual([]);
  });

  it("the allowlist is exact (a stale entry fails)", () => {
    for (const a of ALLOWLIST) {
      const n = all.filter((h) => h.file === a.file && h.text.includes(a.token)).length;
      expect(n, `${a.file} ${a.token}: ${a.reason}`).toBe(a.count);
    }
  });

  it("the guard can fail: fixtures", () => {
    const bad = [
      'x = "focus-visible:ring-ring/50"',
      'x = "has-[:focus-visible]:ring-ring/50"',
      "focus-visible:ring-destructive/20",
      "dark:focus-visible:ring-destructive/40",
      "focus-visible:border-destructive/40",
    ];
    for (const b of bad) expect(findHits("f.tsx", b), b).toHaveLength(1);
    expect(findHits("ui.css", "  @apply border-border outline-ring/50;")).toHaveLength(1);
    const good = [
      "focus-visible:ring-ring",
      "focus-visible:ring-destructive",
      "aria-invalid:ring-destructive/20",
      "/* ring-ring/50 */",
      "// focus-visible:ring-ring/50",
    ];
    for (const g of good) expect(findHits("f.tsx", g), g).toEqual([]);
  });

  it("the failure message names the file, the line and the fix", () => {
    const hits = findHits("components/X.tsx", "a\nb\nclass=\"ring-ring/50\"");
    expect(hits[0]).toMatchObject({ file: "components/X.tsx", line: 3 });
    // VERIFY-PLAN: the plan asks for the sed hint in the message too, not only file and line.
    const message = failureMessage(hits);
    expect(message).toContain("components/X.tsx:3 ring-ring/50");
    expect(message).toContain("sed -i 's#ring-ring/50#ring-ring#g' src/components/X.tsx");
    expect(failureMessage(findHits("f.tsx", "focus-visible:ring-destructive/20"))).toContain(
      "sed -i 's#ring-destructive/20#ring-destructive#g' src/f.tsx",
    );
  });
});
