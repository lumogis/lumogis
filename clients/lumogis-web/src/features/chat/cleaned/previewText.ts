// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Pure rules of the online preview (LUM-1127): the text cut into pieces a member can tap, and
// what a tap means for the choices Core takes (always the whole wanted state).

import type { CleanedChoice, CleanedItem } from "../../../api/cleanedChat";

export type Piece = { kind: "label"; text: string; item: CleanedItem } | { kind: "word" | "other"; text: string };

export const NO_CHOICE: CleanedChoice = { show: [], hide: [], remove: [] };

// A label as Core writes it, or a word: letters and digits, joined by single signs ("1,200",
// "Kohl-Meier", "o'clock"). Everything between them is left as it is.
const PIECE = /(\[[A-Z]+(?:_[A-Z]+)*_\d+\])|([\p{L}\p{N}\p{M}]+(?:[.,:/'’-][\p{L}\p{N}\p{M}]+)*)/gu;
const POSSESSIVE = /['’]s$/;

/** Joined again, the pieces are the text, character for character. */
export function pieces(text: string, items: readonly CleanedItem[]): Piece[] {
  const byLabel = new Map(items.map((i) => [i.label, i]));
  const out: Piece[] = [];
  const add = (kind: "word" | "other", t: string): void => {
    if (t !== "") out.push({ kind, text: t });
  };
  let at = 0;
  for (const m of text.matchAll(PIECE)) {
    add("other", text.slice(at, m.index));
    at = m.index + m[0].length;
    const item = m[1] !== undefined ? byLabel.get(m[1]) : undefined;
    if (item !== undefined) out.push({ kind: "label", text: m[0], item });
    else if (m[2] !== undefined) {
      const bare = m[2].replace(POSSESSIVE, "");
      add("word", bare);
      add("other", m[2].slice(bare.length));
    } else add("other", m[0]);
  }
  add("other", text.slice(at));
  return out;
}

function fold(s: string): string {
  return s.normalize("NFC").trim().replace(/\s+/g, " ").toLowerCase();
}

function wordsOf(s: string): string[] {
  return fold(s).match(/[\p{L}\p{N}\p{M}]+/gu) ?? [];
}

/** The single words of the values the member let through, to mark them in the text. */
export function shownWords(items: readonly CleanedItem[]): Set<string> {
  return new Set(items.filter((i) => i.shown).flatMap((i) => wordsOf(i.value)));
}

export function isShownWord(word: string, shown: ReadonlySet<string>): boolean {
  const own = wordsOf(word);
  return own.length > 0 && own.every((w) => shown.has(w));
}

/** Let a hidden value go. A word the member hid themselves is simply no longer hidden. */
export function showItem(choice: CleanedChoice, item: CleanedItem): CleanedChoice {
  const hide = choice.hide.filter((w) => fold(w) !== fold(item.value));
  if (item.type === "CHOSEN") return { ...choice, hide };
  return { ...choice, hide, show: [...new Set([...choice.show, item.label])] };
}

export function hideItem(choice: CleanedChoice, item: CleanedItem): CleanedChoice {
  return { ...choice, show: choice.show.filter((l) => l !== item.label) };
}

/** Hide a word. Inside a value that was shown again, the whole value is hidden again. */
export function hideWord(choice: CleanedChoice, word: string, items: readonly CleanedItem[]): CleanedChoice {
  const wanted = wordsOf(word);
  if (wanted.length === 0) return choice;
  const inside = items.filter((i) => {
    const have = wordsOf(i.value);
    return i.shown && wanted.every((w) => have.includes(w));
  });
  if (inside.length > 0) return inside.reduce(hideItem, choice);
  const clean = word.trim();
  return choice.hide.some((w) => fold(w) === fold(clean)) ? choice : { ...choice, hide: [...choice.hide, clean] };
}

export function leaveOut(choice: CleanedChoice, ids: readonly string[]): CleanedChoice {
  return { ...choice, remove: [...new Set([...choice.remove, ...ids])] };
}

export function putBack(choice: CleanedChoice, ids: readonly string[]): CleanedChoice {
  return { ...choice, remove: choice.remove.filter((id) => !ids.includes(id)) };
}
