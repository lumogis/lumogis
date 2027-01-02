// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One name per concept (LUM-1016). Data only: no imports, so Playwright can load
// it. `tests/design/vocabulary.test.ts` bans the `avoid` words in user-visible
// strings; `tests/e2e/phone_layout.spec.ts` checks them in the rendered Settings
// pages. Patterns are case-sensitive regex sources, written so the sentence-case
// and lower-case forms both match (a word is no less technical mid-sentence).
// `Core` (capital only), `FalkorDB`, `Qdrant` and `Postgres` are proper nouns.

/** "members": banned only in member-visible files. "everyone": admin pages too. */
export type GlossaryAudience = "everyone" | "members";

export interface GlossaryEntry {
  /** What the concept is, in one plain line (for reviewers). */
  concept: string;
  /** The name users see. */
  name: string;
  /** Words never shown for this concept; each is a RegExp source. */
  avoid: Array<{ pattern: string; say: string; audience: GlossaryAudience }>;
  note?: string;
}

export const GLOSSARY: readonly GlossaryEntry[] = [
  {
    concept: "The place your documents live",
    name: "Library (a single item: document)",
    avoid: [{ pattern: "\\b[Cc]orpus\\b", say: "Library", audience: "everyone" }],
  },
  {
    concept: "Where Lumogis reads feeds, web pages and Paperless from",
    name: "Feeds and web pages, Paperless (one: a source)",
    avoid: [],
    note: "Covered by the Connected service ban on \"connector\".",
  },
  {
    concept: "A signed-in outside service",
    name: "Connected service",
    avoid: [
      { pattern: "\\b[Cc]onnectors?\\b", say: "connected service", audience: "everyone" },
      {
        pattern: "\\b[Tt]echnical name\\b",
        say: "(remove it, or show it in admin details)",
        audience: "everyone",
      },
    ],
  },
  {
    concept: "People, places and things Lumogis learned",
    name: "What Lumogis knows (one: entry)",
    avoid: [
      { pattern: "\\b[Ee]ntit(?:y|ies)\\b", say: "entry / entries", audience: "everyone" },
      { pattern: "\\b[Nn]odes?\\b", say: "entry", audience: "everyone" },
    ],
  },
  {
    concept: "A sentence about yourself that you asked Lumogis to remember, or said yes to",
    name: "Fact (the page: What Lumogis knows about you)",
    avoid: [],
    note: "Not an entry: an entry is a person, place or thing on the What Lumogis knows page.",
  },
  {
    concept: "The optional add-on that links entries",
    // One name for everyone since LUM-1061 (ADR 309): members see a "Knowledge graph" row and
    // page once it is on (Thomas, 2026-12-04). The engine's name stays admin-only.
    name: "Knowledge graph",
    avoid: [
      { pattern: "\\bFalkorDB\\b", say: "Knowledge graph", audience: "members" },
    ],
  },
  {
    concept: "Who can see an item",
    // LUM-893: documents say "Family"; chats, entries and notes follow when they can be moved.
    name: "Documents: Only you / Family. Chats, entries and notes: Only you / Shared with the household (badges Personal / Shared / Built in)",
    avoid: [{ pattern: "\\b[Ss]copes?\\b", say: "Who sees it", audience: "everyone" }],
  },
  {
    concept: "Local AI models",
    name: "Local AI",
    avoid: [{ pattern: "\\b[Oo]llama\\b", say: "local AI", audience: "everyone" }],
  },
  {
    concept: "Lumogis's server side",
    name: "Lumogis",
    avoid: [
      { pattern: "\\b[Oo]rchestrator\\b", say: "Lumogis", audience: "everyone" },
      { pattern: "\\bCore\\b", say: "Lumogis", audience: "everyone" },
      { pattern: "\\b[Bb]ackend\\b", say: "Lumogis", audience: "everyone" },
    ],
  },
  {
    concept: "Developer extensions",
    name: "(developer pages only)",
    avoid: [{ pattern: "\\b[Cc]apabilit(?:y|ies)\\b", say: "tool", audience: "everyone" }],
  },
  {
    concept: "Storage engines",
    name: "(never named to members)",
    avoid: [
      {
        pattern: "\\b(?:Qdrant|Postgres(?:QL)?)\\b",
        say: "document search / Lumogis's database",
        audience: "members",
      },
    ],
  },
  {
    concept: "Access keys",
    name: "Key",
    avoid: [{ pattern: "\\b[Tt]oken prefix\\b", say: "key", audience: "everyone" }],
  },
  {
    concept: "The model that answers",
    name: "AI model (local AI / online AI service)",
    avoid: [{ pattern: "\\bLLMs?\\b", say: "AI model", audience: "everyone" }],
  },
  {
    concept: "What Lumogis can recall when it answers you",
    name: "Memory",
    avoid: [
      { pattern: "\\b[Cc]ommit(?:ted)?\\b", say: "save / saved to memory", audience: "members" },
      { pattern: "\\b[Ii]ndex(?:ed)?\\b", say: "read / added to memory", audience: "members" },
    ],
  },
  {
    concept: "A group of chats that share files and instructions and keep their chat memory apart",
    // LUM-1040: the boundary is "chat memory": what a chat remembers from your other chats.
    // Never "memory" alone, which reads as What Lumogis knows (the entries), a household-wide list.
    name: "Project (its chats keep their chat memory to the project; never \"memory\" alone)",
    avoid: [],
    note: "A project's chats do not remember your other chats, and your other chats do not remember them. What Lumogis knows and the Library stay household-wide.",
  },
  {
    concept: "Something you wrote, photographed or recorded on the Notes page",
    name: "Note",
    avoid: [{ pattern: "\\b[Cc]aptures?\\b", say: "note / notes (the page is Notes)", audience: "members" }],
  },
];

/** Flattened avoid list, compiled once. */
let compiled: Array<{ re: RegExp; say: string; audience: GlossaryAudience }> | null = null;

export function bannedWords(): Array<{ re: RegExp; say: string; audience: GlossaryAudience }> {
  if (compiled === null) {
    compiled = GLOSSARY.flatMap((e) =>
      e.avoid.map((a) => ({ re: new RegExp(a.pattern), say: a.say, audience: a.audience })),
    );
  }
  return compiled;
}
