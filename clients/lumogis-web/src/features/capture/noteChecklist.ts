// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The text form of a checklist (LUM-977 step 3). A checklist is stored as lines in the note's
// text, `- [ ] milk` / `- [x] eggs`, in the order the member wrote them. A text is a checklist
// when it has at least one non-blank line and every non-blank line has that shape.

export interface ChecklistItem {
  checked: boolean;
  text: string;
}

const ITEM_LINE = /^- \[( |x|X)\] ?(.*)$/;

/** Everything that ends a line, U+2028 and U+2029 included: `.` above stops at each of them. */
export const LINE_BREAKS = /\r\n|[\r\n\u2028\u2029]/;

function parseLine(line: string): ChecklistItem | null {
  const m = ITEM_LINE.exec(line.replace(/\r$/, ""));
  return m ? { checked: m[1] !== " ", text: m[2]!.trim() } : null;
}

const filledLines = (text: string): string[] => text.split("\n").filter((l) => l.trim() !== "");

const writeLine = (item: ChecklistItem): string => `- [${item.checked ? "x" : " "}] ${item.text}`;

/** The items, or `null` when the text is not a checklist. */
export function parseChecklist(text: string): ChecklistItem[] | null {
  const lines = filledLines(text);
  if (lines.length === 0) return null;
  const items: ChecklistItem[] = [];
  for (const line of lines) {
    const item = parseLine(line);
    if (!item) return null;
    items.push(item);
  }
  return items;
}

export function isChecklistText(text: string): boolean {
  return parseChecklist(text) !== null;
}

/** One line per item; blank items are dropped, so a list of blank items is `""`. */
export function serializeChecklist(items: ReadonlyArray<ChecklistItem>): string {
  return items
    .map((i) => ({ checked: i.checked, text: i.text.split(LINE_BREAKS).join(" ").trim() }))
    .filter((i) => i.text !== "")
    .map(writeLine)
    .join("\n");
}

/** Each line becomes an item; a line that already is one keeps its mark. */
export function textToChecklist(text: string): string {
  return serializeChecklist(filledLines(text).map((l) => parseLine(l) ?? { checked: false, text: l }));
}

/** Every item's words, ticked ones included, without the marks. Other text is left as it is. */
export function checklistToText(text: string): string {
  const items = parseChecklist(text);
  if (!items) return text;
  return items
    .map((i) => i.text)
    .filter((t) => t !== "")
    .join("\n");
}

/** Flip the mark of the `index`-th item that has words; every other character stays. */
export function toggleItem(text: string, index: number): string {
  let seen = -1;
  return text
    .split("\n")
    .map((line) => {
      const item = parseLine(line);
      if (!item || item.text === "") return line;
      seen += 1;
      if (seen !== index) return line;
      return line.replace(/^- \[( |x|X)\]/, item.checked ? "- [ ]" : "- [x]");
    })
    .join("\n");
}

/**
 * The text with every tick read as unticked. Mirrors the server's rule (migration 097's trigger,
 * which decides whether a save moves the note's edit time).
 */
export function withoutTicks(text: string): string {
  return text.replace(/(^|\n)- \[[xX]\]/g, "$1- [ ]");
}

/** True when nothing but ticks differs (the server leaves the edit time alone). */
export function isTickOnlyChange(before: string, after: string): boolean {
  return withoutTicks(before.trim()) === withoutTicks(after.trim());
}
