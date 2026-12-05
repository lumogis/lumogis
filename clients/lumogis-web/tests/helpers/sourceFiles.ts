// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1010 — one walker over `src/` for the tests that scan source text
// (storageInventory, reachability, userDocs). Moved out of storageInventory.test.ts.

import { readdirSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const SRC_DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "src");

/** Every `.ts` / `.tsx` file under `dir`, skipping any `generated` directory. */
export function walkSourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) out.push(...walkSourceFiles(full));
    else if (/\.(ts|tsx)$/.test(name) && !name.includes("/generated/") && !full.includes(`${path.sep}generated${path.sep}`)) {
      out.push(full);
    }
  }
  return out;
}

/** Drop comments so prose that names a forbidden call does not trip the guard. */
export function stripComments(text: string): string {
  // Line comments first: a line comment such as `// legacy /settings/*.` must not open a block.
  return text.replace(/(^|[^:"'`])\/\/.*$/gm, "$1").replace(/\/\*[\s\S]*?\*\//g, "");
}
