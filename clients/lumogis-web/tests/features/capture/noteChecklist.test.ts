// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The checklist text form (LUM-977 step 3).

import { describe, expect, it } from "vitest";

import {
  checklistToText,
  isChecklistText,
  isTickOnlyChange,
  parseChecklist,
  serializeChecklist,
  textToChecklist,
  toggleItem,
  withoutTicks,
} from "../../../src/features/capture/noteChecklist";

// The same six cases as `TICK_CASES` in
// `orchestrator/tests/integration/test_capture_notes_search_live.py`: the server's trigger and the
// web's mirror of it must agree on what a tick is.
const TICK_CASES: Array<[string, string, string, boolean]> = [
  ["tick", "- [ ] a\n- [ ] b", "- [ ] a\n- [x] b", true],
  ["untick", "- [x] a\n- [ ] b", "- [ ] a\n- [ ] b", true],
  ["capital X", "- [ ] a\n- [ ] b", "- [X] a\n- [ ] b", true],
  ["tick and a word", "- [ ] a\n- [ ] b", "- [x] a\n- [ ] c", false],
  ["reorder", "- [ ] a\n- [ ] b", "- [ ] b\n- [ ] a", false],
  ["not at a line start", "text - [ ] a", "text - [x] a", false],
];

// The same cases as `CHECKLIST_CASES` in `orchestrator/tests/test_note_learn.py`: the server
// refuses to learn from a checklist by its own copy of the rule.
const CHECKLIST_CASES: Array<[string, boolean]> = [
  ["", false],
  ["  \n ", false],
  ["- [ ] a", true],
  ["- [x] a\n\n- [X] b", true],
  ["- [ ] a\r\n- [x] b", true],
  ["- [ ] a\ntext", false],
  ["text", false],
  ["-[ ] a", false],
  ["- [ ]", true],
  ["- [ ] a\u2028b", false],
  ["- [ ] a\n\ufeff", true],
  ["- [ ] a\n-", false],
];

describe("what counts as a checklist (shared with the server)", () => {
  it.each(CHECKLIST_CASES)("%j → %s", (text, expected) => {
    expect(isChecklistText(text)).toBe(expected);
  });
});

describe("noteChecklist", () => {
  it("W1 a checklist has at least one line and every non-blank line is an item", () => {
    expect(isChecklistText("- [ ] a\n- [x] b")).toBe(true);
    expect(isChecklistText("- [ ] a\n\n- [ ] b")).toBe(true);
    expect(isChecklistText("- [ ] a\nand more")).toBe(false);
    expect(isChecklistText("")).toBe(false);
    expect(isChecklistText("\n\n")).toBe(false);
    expect(isChecklistText("- [] a")).toBe(false);
    // The server strips the end of a text, so an empty last item arrives without its space.
    expect(parseChecklist("- [ ] a\n- [ ]")).toEqual([
      { checked: false, text: "a" },
      { checked: false, text: "" },
    ]);
    expect(parseChecklist("plain")).toBeNull();
  });

  it("W2 round-trips, drops blank lines and blank items, writes [X] as [x]", () => {
    const items = parseChecklist("- [X] eggs\n\n- [ ] milk")!;
    expect(items).toEqual([
      { checked: true, text: "eggs" },
      { checked: false, text: "milk" },
    ]);
    expect(serializeChecklist(items)).toBe("- [x] eggs\n- [ ] milk");
    expect(serializeChecklist([])).toBe("");
    expect(serializeChecklist([{ checked: true, text: "  " }])).toBe("");
  });

  it("W3 converts text to a list and back", () => {
    expect(textToChecklist("a\n\nb")).toBe("- [ ] a\n- [ ] b");
    expect(textToChecklist("- [x] a\nb")).toBe("- [x] a\n- [ ] b");
    expect(textToChecklist("")).toBe("");
    expect(checklistToText("- [x] eggs\n- [ ] milk")).toBe("eggs\nmilk");
    expect(checklistToText("just words")).toBe("just words");
  });

  it("W4 toggleItem changes only the mark of one line", () => {
    const text = "- [ ] a\n\n- [ ] \n- [ ] b \n- [x] c";
    expect(toggleItem(text, 1)).toBe("- [ ] a\n\n- [ ] \n- [x] b \n- [x] c");
    expect(toggleItem(text, 2)).toBe("- [ ] a\n\n- [ ] \n- [ ] b \n- [ ] c");
  });

  it.each(TICK_CASES)("W5 tick-only: %s", (_name, before, after, tickOnly) => {
    expect(isTickOnlyChange(before, after)).toBe(tickOnly);
    expect(withoutTicks(before) === withoutTicks(after)).toBe(tickOnly);
  });

  it("W6 a mark in the middle of an item survives a round-trip", () => {
    const text = "- [ ] write - [ ] on paper";
    expect(serializeChecklist(parseChecklist(text)!)).toBe(text);
  });
});
