// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Where the names Core sent become links in an answer (LUM-1037). Core finds the names of
// entries the asker can see and sends `{ entity_id, text }` hints; this file only *places*
// them. It never links a name Core did not send, and it never links inside code, headings,
// existing links, images, HTML or table header cells (the renderer links nothing there).
//
// The one placement rule, for the whole answer: refs are taken longest `text` first
// (ties: the order Core sent them); each takes the first word-boundary occurrence of its
// exact text, in reading order across the answer's linkable leaves, whose span does not
// overlap a span already taken. A ref with no free occurrence is dropped. So with
// "Anna Schmidt came. Later Anna left." and refs "Anna Schmidt" and "Anna", "Anna" links the
// lone later one, as Core meant (its longest-match scan consumed the first).
//
// A "leaf" is one text node the renderer produces: a `text` / `escape` token with no nested
// tokens. `marked` keeps `&`, `"` and `’` raw in a leaf (not `&amp;`); a Vitest case pins
// that, so an upgrade that starts escaping fails a test instead of silently losing links.
//
// Core and this file share one set of cases, `tests/fixtures/entry-link-cases.json`
// (Core test U20, Vitest W16). A change to either side's rules adds a case there first.

import type { Token, Tokens } from "marked";

export interface EntryRef {
  entity_id: string;
  text: string;
}

export interface PlannedLink {
  ref: EntryRef;
  /** Index of the leaf within its block's linkable leaves, in render order. */
  leaf: number;
  /** Character offset of the link within that leaf. */
  start: number;
}

type Tk = Token | Tokens.Generic;

function inlineLeaves(tokens: Tk[] | undefined, out: string[]): void {
  for (const t of tokens ?? []) {
    const tok = t as Tokens.Generic;
    switch (t.type) {
      case "text":
      case "escape":
        if (tok.tokens) inlineLeaves(tok.tokens as Tk[], out);
        else out.push(String(tok.text ?? ""));
        break;
      case "strong":
      case "em":
      case "del":
        inlineLeaves(tok.tokens as Tk[], out);
        break;
      default:
        break; // codespan, link, image, html, br, checkbox: nothing linkable inside
    }
  }
}

function blockLeaves(t: Tk, out: string[]): void {
  const tok = t as Tokens.Generic;
  switch (t.type) {
    case "paragraph":
      inlineLeaves(tok.tokens as Tk[], out);
      break;
    case "text":
      if (tok.tokens) inlineLeaves(tok.tokens as Tk[], out);
      else out.push(String(tok.text ?? ""));
      break;
    case "blockquote":
      for (const c of (tok.tokens ?? []) as Tk[]) blockLeaves(c, out);
      break;
    case "list":
      for (const item of (tok.items ?? []) as Tokens.ListItem[]) {
        for (const c of item.tokens as Tk[]) blockLeaves(c, out);
      }
      break;
    case "table":
      // Body cells only: the renderer never links a header cell.
      for (const row of (tok.rows ?? []) as Tokens.TableCell[][]) {
        for (const cell of row) inlineLeaves(cell.tokens as Tk[], out);
      }
      break;
    default:
      break; // heading, code, html, hr, space, def: nothing linkable
  }
}

/**
 * The text of exactly the inline leaves the renderer will link in one block, joined with
 * `"\u0000"` so a name never matches across two leaves. Not `tokensToPlainText`: that
 * includes code spans, link labels and headings, which never carry a link.
 */
export function linkableText(block: Token): string {
  const leaves: string[] = [];
  blockLeaves(block, leaves);
  return leaves.join("\u0000");
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** `\b` treats É, ë, Ł, Ö as non-word, so the boundary is Unicode letters and digits. */
function boundaryRegExp(text: string): RegExp {
  return new RegExp(`(?<![\\p{L}\\p{N}_])${escapeRegExp(text)}(?![\\p{L}\\p{N}_])`, "gu");
}

interface Leaf {
  block: number;
  leaf: number;
  text: string;
  claimed: Array<[number, number]>;
}

/** Where each ref goes: block index → its planned links (sorted by leaf, then start). */
export function planEntryLinks(blocks: Token[], refs: readonly EntryRef[]): Map<number, PlannedLink[]> {
  const plan = new Map<number, PlannedLink[]>();
  if (refs.length === 0) return plan;
  const leaves: Leaf[] = [];
  blocks.forEach((b, i) => {
    const texts: string[] = [];
    blockLeaves(b, texts);
    texts.forEach((text, leaf) => leaves.push({ block: i, leaf, text, claimed: [] }));
  });
  const ordered = refs
    .map((ref, order) => ({ ref, order }))
    .filter(({ ref }) => ref.text !== "")
    .sort((a, b) => b.ref.text.length - a.ref.text.length || a.order - b.order);
  for (const { ref } of ordered) {
    const rx = boundaryRegExp(ref.text);
    search: for (const leaf of leaves) {
      rx.lastIndex = 0;
      for (let m = rx.exec(leaf.text); m !== null; m = rx.exec(leaf.text)) {
        const start = m.index;
        const end = start + ref.text.length;
        if (leaf.claimed.some(([s, e]) => start < e && s < end)) continue;
        leaf.claimed.push([start, end]);
        const list = plan.get(leaf.block) ?? [];
        list.push({ ref, leaf: leaf.leaf, start });
        plan.set(leaf.block, list);
        break search;
      }
    }
  }
  for (const list of plan.values()) list.sort((a, b) => a.leaf - b.leaf || a.start - b.start);
  return plan;
}

/**
 * Cut one leaf at the planned offsets: plain strings stay text, a ref becomes a link.
 * It searches nothing; a planned span whose characters no longer equal `ref.text` is
 * skipped, never shifted.
 */
export function splitLeafWithLinks(text: string, links: readonly PlannedLink[]): Array<string | EntryRef> {
  const out: Array<string | EntryRef> = [];
  let at = 0;
  for (const l of [...links].sort((a, b) => a.start - b.start)) {
    const end = l.start + l.ref.text.length;
    if (l.start < at || text.slice(l.start, end) !== l.ref.text) continue;
    if (l.start > at) out.push(text.slice(at, l.start));
    out.push(l.ref);
    at = end;
  }
  if (at < text.length) out.push(text.slice(at));
  return out;
}

/** A stable key of a block's planned links, for the memo comparison. */
export function linksKey(links: readonly PlannedLink[] | undefined): string {
  return links?.map((l) => `${l.ref.entity_id}@${l.leaf}:${l.start}`).join(",") ?? "";
}
