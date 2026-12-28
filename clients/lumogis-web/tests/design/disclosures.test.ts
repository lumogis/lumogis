// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-56 — the turn-on disclosure for web search: short, free of banned words, and it names
// exactly the search engines the shipped SearXNG settings keep (config/searxng/settings.yml
// `keep_only`). Counted on the constant as displayed, engine names included, so a change of
// engine changes the count and the names it must carry.

import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { WEB_SEARCH_TURN_ON_DISCLOSURE } from "../../src/copy/disclosures";
import { bannedWords } from "../../src/copy/glossary";

const MAX_WORDS = 60;
const MAX_SENTENCES = 3;

/** SearXNG engine id → the name a person reads. An engine missing here fails the test on purpose. */
const ENGINE_NAMES: Record<string, string> = {
  duckduckgo: "DuckDuckGo",
  brave: "Brave",
  mojeek: "Mojeek",
  bing: "Bing",
  wikipedia: "Wikipedia",
  startpage: "Startpage",
};

const SETTINGS_PATH = path.join(
  path.dirname(fileURLToPath(import.meta.url)),
  "..", "..", "..", "..", "config", "searxng", "settings.yml",
);

/** The `keep_only` list of the settings file (a plain block list under `engines:`). */
function keepOnly(yaml: string): string[] {
  const lines = yaml.split("\n");
  const at = lines.findIndex((l) => /^\s*keep_only:\s*$/.test(l));
  expect(at, "keep_only is in settings.yml").toBeGreaterThanOrEqual(0);
  const out: string[] = [];
  for (const line of lines.slice(at + 1)) {
    const m = /^\s*-\s*([a-z0-9_]+)\s*(#.*)?$/.exec(line);
    if (m === null) break;
    out.push(m[1]!);
  }
  return out;
}

function sentences(text: string): string[] {
  return text.split(/(?<=[.!?])\s+/).filter((s) => s.trim().length > 0);
}

/** The engine names a text carries, found as whole words from the display table. */
function namedEngines(text: string): string[] {
  return Object.entries(ENGINE_NAMES)
    .filter(([, name]) => new RegExp(`\\b${name}\\b`).test(text))
    .map(([id]) => id);
}

describe("WEB_SEARCH_TURN_ON_DISCLOSURE", () => {
  it(`is at most ${MAX_WORDS} words and ${MAX_SENTENCES} sentences`, () => {
    expect(WEB_SEARCH_TURN_ON_DISCLOSURE.trim().split(/\s+/).length).toBeLessThanOrEqual(MAX_WORDS);
    expect(sentences(WEB_SEARCH_TURN_ON_DISCLOSURE).length).toBeLessThanOrEqual(MAX_SENTENCES);
  });

  it("contains no word the glossary bans", () => {
    for (const b of bannedWords()) {
      expect(new RegExp(b.re.source, "i").test(WEB_SEARCH_TURN_ON_DISCLOSURE), `${b.re} (say "${b.say}")`).toBe(false);
    }
  });

  it("names exactly the engines in config/searxng/settings.yml keep_only", () => {
    const kept = keepOnly(readFileSync(SETTINGS_PATH, "utf8"));
    expect(kept.length).toBeGreaterThan(0);
    for (const id of kept) expect(ENGINE_NAMES[id], `${id} has a display name`).toBeTruthy();
    expect(namedEngines(WEB_SEARCH_TURN_ON_DISCLOSURE).sort()).toEqual([...kept].sort());
  });

  it("says what leaves and what never does, and the level rule", () => {
    expect(WEB_SEARCH_TURN_ON_DISCLOSURE).toContain("internet address");
    expect(WEB_SEARCH_TURN_ON_DISCLOSURE).toContain("Documents, chats and answers are never sent.");
    expect(WEB_SEARCH_TURN_ON_DISCLOSURE).toContain("privacy level allows online lookups");
  });

  it("the checks can fail (fixtures)", () => {
    expect(namedEngines("sent to DuckDuckGo and Brave")).toEqual(["duckduckgo", "brave"]);
    expect(sentences("One. Two. Three. Four.").length).toBeGreaterThan(MAX_SENTENCES);
    expect(keepOnly("engines:\n    keep_only:\n      - a\n      - b # x\n\nother: 1\n")).toEqual(["a", "b"]);
  });
});
