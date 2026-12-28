// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1127: how the text is cut into words to tap, what a tap means, and the sentences.

import { describe, expect, it } from "vitest";

import type { CleanedItem } from "../../../src/api/cleanedChat";
import { hiddenCount, leftOutLines, sendRefusedCopy, staysHomeSentence } from "../../../src/features/chat/cleaned/cleanedWords";
import {
  NO_CHOICE,
  hideItem,
  hideWord,
  isShownWord,
  leaveOut,
  pieces,
  putBack,
  showItem,
  shownWords,
} from "../../../src/features/chat/cleaned/previewText";

const item = (over: Partial<CleanedItem> = {}): CleanedItem => ({
  label: "[PERSON_1]",
  value: "Mia Kohl",
  type: "PERSON",
  unsure: false,
  can_show: true,
  shown: false,
  ...over,
});
const words = (text: string): string[] => pieces(text, []).filter((p) => p.kind === "word").map((p) => p.text);

describe("pieces", () => {
  it("joined again are the text, character for character", () => {
    let seed = 7;
    const next = (n: number): number => (seed = (seed * 48271) % 2147483647) % n;
    const bits = ["[PERSON_1]", "[PERSON_9]", "[", "]", "_1", " ", "\n\n", "Mia's", "ß", "Zoë", "e\u0301", "1,200.50", "-", "'", "’", "<b>", "👨‍👩‍👧", "a@b.de", "https://x.y/z?q=1", "\t"];
    for (let i = 0; i < 300; i += 1) {
      const text = Array.from({ length: next(30) }, () => bits[next(bits.length)]).join("");
      expect(pieces(text, [item()]).map((p) => p.text).join("")).toBe(text);
    }
  });

  it("a known label is a label; one that only looks like it is text", () => {
    const got = pieces("Is [PERSON_1] or [PERSON_2] home?", [item()]);
    expect(got.filter((p) => p.kind === "label").map((p) => p.text)).toEqual(["[PERSON_1]"]);
    expect(got.some((p) => p.kind === "word" && p.text.includes("PERSON"))).toBe(false);
  });

  it("keeps names and amounts together and drops the possessive", () => {
    expect(words("Mia's Kohl-Meier paid 1,200.50, Zoë didn't.")).toEqual(["Mia", "Kohl-Meier", "paid", "1,200.50", "Zoë", "didn't"]);
  });
});

describe("what a tap means", () => {
  it("show a hidden value, and hide it again", () => {
    const shown = showItem(NO_CHOICE, item());
    expect(shown).toEqual({ show: ["[PERSON_1]"], hide: [], remove: [] });
    expect(showItem(shown, item())).toEqual(shown);
    expect(hideItem(shown, item({ shown: true }))).toEqual(NO_CHOICE);
  });

  it("a word the member hid is no longer hidden, rather than shown by its label", () => {
    const own = hideWord(NO_CHOICE, "Oslo", []);
    expect(own.hide).toEqual(["Oslo"]);
    expect(showItem(own, item({ label: "[HIDDEN_1]", value: "oslo", type: "CHOSEN" }))).toEqual(NO_CHOICE);
  });

  it("a value that was hidden twice is shown with one press", () => {
    const twice = hideWord(NO_CHOICE, "Mia Kohl", [item()]);
    expect(showItem(twice, item())).toEqual({ show: ["[PERSON_1]"], hide: [], remove: [] });
  });

  it("a word inside a shown name hides the whole name; a part of a word does not count", () => {
    const shown = showItem(NO_CHOICE, item());
    const items = [item({ shown: true })];
    expect(hideWord(shown, "Kohl", items)).toEqual(NO_CHOICE);
    expect(hideWord(shown, "Koh", items)).toEqual({ ...shown, hide: ["Koh"] });
  });

  it("hides a word once, and nothing for signs only", () => {
    const once = hideWord(NO_CHOICE, " Oslo ", []);
    expect(hideWord(once, "OSLO", [])).toBe(once);
    expect(hideWord(once, "?!", [])).toBe(once);
  });

  it("leaves parts out and puts them back", () => {
    const out = leaveOut(NO_CHOICE, ["earlier-1", "earlier-2"]);
    expect(leaveOut(out, ["earlier-1"]).remove).toEqual(["earlier-1", "earlier-2"]);
    expect(putBack(out, ["earlier-1"]).remove).toEqual(["earlier-2"]);
  });

  it("marks the words of a shown value", () => {
    const shown = shownWords([item({ shown: true }), item({ value: "Oslo" })]);
    expect([isShownWord("mia", shown), isShownWord("Kohl", shown), isShownWord("Oslo", shown), isShownWord("?", shown)]).toEqual([
      true, true, false, false,
    ]);
  });
});

describe("the sentences", () => {
  it("say why parts stay home, once per document and counted for earlier messages", () => {
    expect(
      leftOutLines([
        { kind: "extract", reason: "money_paper", source: "payslip.pdf" },
        { kind: "earlier", reason: "unsure", source: null },
        { kind: "earlier", reason: "unsure", source: null },
      ]),
    ).toEqual([
      "payslip.pdf stays home: it looks like a payslip, bank or tax paper.",
      "2 earlier messages stay home: Lumogis can't tell if it is private.",
    ]);
  });

  it("count, refuse and never promise anonymity", () => {
    expect([0, 1, 4].map(hiddenCount)).toEqual(["nothing hidden", "1 item hidden", "4 items hidden"]);
    expect(sendRefusedCopy(409, "stays_home_health")).toBe(staysHomeSentence("health"));
    expect(sendRefusedCopy(409, "stale_history")).toBeNull();
    expect(staysHomeSentence("something_new" as never)).toBe(staysHomeSentence("check_failed"));
    expect(staysHomeSentence(null)).not.toMatch(/anonym/i);
  });
});
