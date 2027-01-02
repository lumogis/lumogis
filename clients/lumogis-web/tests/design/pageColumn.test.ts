// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One page column (LUM-1072). The shell centres every page in one column
// (`.lumogis-shell__page`, widths `--lumogis-page-w` / `--lumogis-page-w-wide`,
// chosen by `pathToPageWidth`). Pages fill it: a page or card that sets its own
// page-scale width (`max-w-2xl`…) sits at the left of the column again, and a page
// that centres itself (`mx-auto`) fights the shell. Only the full-height chat pages,
// which the shell leaves full width, centre their own thread, and they use the token.

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { pathToPageWidth } from "../../src/components/shell/pageWidth";
import { stripComments } from "../helpers/sourceFiles";

const SRC = resolve(__dirname, "../../src");

/** Page-scale widths with no breakpoint prefix (a dialog's `sm:max-w-2xl` is fine). */
const PAGE_WIDTH = /(?<![\w:-])max-w-(?:xl|[2-7]xl|screen-\w+)(?![\w-])/;
/** A page centring itself. EmptyState and ErrorState centre a small block inside the column. */
const SELF_CENTRING = /(?<![\w:-])mx-auto(?![\w-])/;

/** The pages the shell leaves full width ("full" in pathToPageWidth). */
// LUM-1040: the project page lives under /chat/, so the shell leaves it full width too.
const FULL_WIDTH_PAGES = ["features/chat/", "features/projects/ProjectPage.tsx"];
const CENTRED_BLOCKS = new Set(["components/page/EmptyState.tsx", "components/page/ErrorState.tsx"]);

export function offenders(files: Record<string, string>): string[] {
  return Object.entries(files)
    .filter(([path]) => (path.startsWith("features/") || path.startsWith("components/page/")) && path.endsWith(".tsx"))
    .filter(([path]) => !FULL_WIDTH_PAGES.some((p) => path.startsWith(p)))
    .filter(([path, text]) => {
      const code = stripComments(text);
      return PAGE_WIDTH.test(code) || (!CENTRED_BLOCKS.has(path) && SELF_CENTRING.test(code));
    })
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

describe("one page column", () => {
  it("no page sets its own page width or centres itself", () => {
    expect(offenders(sources(SRC))).toEqual([]);
  });

  it("catches each pattern (the check can fail)", () => {
    expect(
      offenders({
        "features/x/A.tsx": '<Card className="mb-4 max-w-2xl">',
        "features/x/B.tsx": '<section className="mx-auto w-full p-4">',
        "features/x/C.tsx": '<div className="relative max-w-xl">',
        "components/page/D.tsx": "cn('max-w-3xl', x)",
        "features/x/E.tsx": '<DialogContent className="sm:max-w-2xl"><Input className="max-w-md" />',
        "features/chat/F.tsx": '<div className="mx-auto max-w-(--lumogis-page-w)">',
        "components/page/EmptyState.tsx": '"mx-auto flex max-w-md"',
      }),
    ).toEqual(["components/page/D.tsx", "features/x/A.tsx", "features/x/B.tsx", "features/x/C.tsx"]);
  });

  it("column pages keep the scrollbar's space, so they do not shift sideways", () => {
    const css = stripComments(readFileSync(join(SRC, "design/tokens.css"), "utf8"));
    expect(css).toMatch(/\.lumogis-shell__main:has\(> \.lumogis-shell__page\)\s*\{\s*scrollbar-gutter:\s*stable;/);
  });

  it("chat pages are full width, Settings wide, every other page the column", () => {
    expect(pathToPageWidth("/chat")).toBe("full");
    expect(pathToPageWidth("/chat/temporary")).toBe("full");
    expect(pathToPageWidth("/chat/abc")).toBe("full");
    // The old document chat address only redirects into a chat; it renders nothing of its own.
    expect(pathToPageWidth("/documents/d1/chat")).toBe("column");
    expect(pathToPageWidth("/settings")).toBe("wide");
    expect(pathToPageWidth("/settings/profile")).toBe("wide");
    for (const p of ["/search", "/documents", "/documents/d1", "/capture", "/email", "/email/attachments", "/email/sorted", "/approvals", "/entities", "/entities/e1", "/chatter"]) {
      expect(pathToPageWidth(p), p).toBe("column");
    }
  });
});
