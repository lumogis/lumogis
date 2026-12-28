// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1145 — own words: splitting a text into sentences, joining what was read into
// one card per place, and what saving those cards sends.
import type { LabelSuggestion, NewRule, Place, SenderPick } from "../../api/emailOwnWords";
import type { CategoryItem, CategoryPatchItem, RuleMatch } from "../../api/meEmailLabels";
import { describeError, type DescribedError } from "../../copy/errors";
import { labelSlug } from "./labelSlug";

export const MAX_SENTENCE = 300;
export const MAX_SENTENCES = 20;
export const MAX_DESCRIPTION = 400;
/** A save in flight, for who must wait for it. */
export const OWN_SAVE_KEY = ["email", "own-save"];

const ABBREVIATION =
  /(^|[\s("'])(dr|mr|mrs|ms|prof|st|nr|etc|usw|bzw|ca|e\.\s?g|i\.\s?e|z\.\s?b|d\.\s?h|z|d)$/i;
/** "3. Klasse": the full stop belongs to the number. */
const NUMBER = /(^|[\s("'])\d{1,2}$/;

/** A piece over the limit is cut at the last comma or space before it. */
function cut(piece: string): string[] {
  const out: string[] = [];
  let rest = piece;
  while (rest.length > MAX_SENTENCE) {
    const head = rest.slice(0, MAX_SENTENCE);
    const comma = head.lastIndexOf(",");
    const at = comma > 0 ? comma : head.lastIndexOf(" ");
    out.push(rest.slice(0, at > 0 ? at : MAX_SENTENCE));
    rest = rest.slice(at > 0 ? at + 1 : MAX_SENTENCE).trim();
  }
  out.push(rest);
  return out;
}

/** Sentences end at `.!?;` and line ends. A full stop inside an address or a number
 *  has no space after it, so it doesn't end one. */
export function splitSentences(text: string): string[] {
  // List marks are not part of a sentence. "3." is one only in a list that starts at 1,
  // else it can be "3. Klasse".
  const mark = /(^|\n)\s*1[.)]\s/.test(text) ? /^(?:\d{1,2}[.)]|[-*•])\s+/ : /^(?:\d{1,2}\)|[-*•])\s+/;
  const pieces: string[] = [];
  let start = 0;
  for (const m of text.matchAll(/[.!?]+(?=\s|$)|;|\n/g)) {
    if (m[0] === ".") {
      const before = text.slice(start, m.index);
      if (ABBREVIATION.test(before)) continue;
      if (NUMBER.test(before) && /^\.[ \t]+\p{L}/u.test(text.slice(m.index))) continue;
    }
    pieces.push(text.slice(start, m.index));
    start = m.index + m[0].length;
  }
  pieces.push(text.slice(start));
  return pieces
    .map((p) => p.trim().replace(mark, ""))
    .filter((p) => /[\p{L}\p{N}]/u.test(p))
    .flatMap(cut)
    .filter(Boolean);
}

const DOMAIN = /^[^\s@,<>]+\.[^\s@,<>.]{2,}$/;

/** Addresses and domains separated by commas; `bad` is what is neither. */
export function parseSenders(text: string): { sender: string[]; domain: string[]; bad: string[] } {
  const found = { sender: [] as string[], domain: [] as string[], bad: [] as string[] };
  for (const raw of text.split(",")) {
    const value = raw.trim().toLowerCase();
    if (!value) continue;
    const at = value.indexOf("@");
    const domain = value.slice(at + 1);
    if (!DOMAIN.test(domain)) found.bad.push(raw.trim());
    else if (at > 0) found.sender.push(value);
    else found.domain.push(domain);
  }
  return found;
}

export const pickKey = (p: SenderPick) => `${p.kind}:${p.value}`;

export interface SenderChoice {
  said: string;
  picks: SenderPick[];
  chosen: string[];
  /** "Type an address" is open. */
  typing: boolean;
  typed: string;
}

/** What one sentence says about one place. */
export interface Part {
  sentence: string;
  senders: SenderChoice[];
  values: { pick: SenderPick; on: boolean }[];
  words: string[];
  about: string;
  /** A ready rule, from a suggestion. */
  match?: RuleMatch;
}

export interface Draft {
  id: string;
  slug: string | null;
  /** The name of a new label; the user can change it. */
  name: string;
  parent: string;
  on: boolean;
  /** "Lumogis can't do exceptions yet." */
  exception: boolean;
  parts: Part[];
  /** The description as the user changed it; null = as put together. */
  edited: string | null;
  /** The label that existed when it was changed. */
  editedFor?: string;
  /** The accepted suggestion. */
  key?: string;
}

const fold = (s: string) => s.trim().toLocaleLowerCase();

/** Sentences for the same place are joined into one card. */
export function addPlaces(
  drafts: Draft[],
  places: Place[],
  sentence: string,
  exception: boolean,
): Draft[] {
  const out = [...drafts];
  for (const place of places) {
    const part: Part = {
      sentence,
      senders: place.senders.map((s) => ({
        ...s,
        // Exactly one is ticked; with several the card asks.
        chosen: s.picks.length === 1 ? [pickKey(s.picks[0])] : [],
        typing: false,
        typed: "",
      })),
      values: place.values.map((pick) => ({ pick, on: true })),
      words: place.words,
      about: place.about,
    };
    const id = place.slug ? `slug:${place.slug}` : `new:${fold(place.label)}`;
    const i = out.findIndex((d) => d.id === id);
    if (i >= 0) {
      // A description already changed by hand gets the new sentence's part too.
      const more = adds(part);
      const edited = out[i].edited;
      out[i] = {
        ...out[i],
        edited: edited !== null && more ? [edited, more].filter(Boolean).join("; ") : edited,
        exception: out[i].exception || exception,
        parts: [...out[i].parts, part],
      };
    } else {
      out.push({
        id,
        slug: place.slug,
        name: place.label,
        parent: place.slug ? place.parent : place.parent || "admin",
        on: place.on,
        exception,
        parts: [part],
        edited: null,
      });
    }
  }
  return out;
}

export function suggestionDraft(s: LabelSuggestion): Draft {
  return {
    id: `suggestion:${s.key}`,
    slug: null,
    name: s.label,
    parent: s.parent || "admin",
    on: true,
    exception: false,
    parts: [
      { sentence: "", senders: [], values: [], words: [], about: s.about, match: s.match ?? undefined },
    ],
    edited: null,
    key: s.key,
  };
}

/** The addresses and domains a sender choice stands for. A typed address takes the
 *  place of "everyone at" its company. */
export function chosenOf(choice: SenderChoice): { sender: string[]; domain: string[] } {
  const typed = choice.typing ? parseSenders(choice.typed) : { sender: [], domain: [] };
  const covered = (domain: string) =>
    typed.sender.some((a) => a.endsWith(`@${domain}`) || a.endsWith(`.${domain}`));
  const out = { sender: [...typed.sender], domain: [...typed.domain] };
  for (const p of choice.picks) {
    if (!choice.chosen.includes(pickKey(p))) continue;
    if (p.kind === "domain" && covered(p.value)) continue;
    out[p.kind].push(p.value);
  }
  return out;
}

const none = (c: { sender: string[]; domain: string[] }) => !c.sender.length && !c.domain.length;

/** A sender was named and no address is chosen for it. */
function unanswered(part: Part): boolean {
  return (
    part.senders.some((s) => none(chosenOf(s))) ||
    (part.values.length > 0 && part.values.every((v) => !v.on))
  );
}

/** What a sentence adds to the description. With its senders chosen, the rule says it all. */
function adds(part: Part): string {
  if (unanswered(part)) return part.about || part.sentence;
  return part.senders.length ? "" : part.about;
}

/** One rule per kind of sender; the words go into each. */
function partRules(part: Part): RuleMatch[] {
  if (part.match) return [part.match];
  const sender: string[] = [];
  const domain: string[] = [];
  for (const s of part.senders) {
    const c = chosenOf(s);
    sender.push(...c.sender);
    domain.push(...c.domain);
  }
  for (const v of part.values) if (v.on) (v.pick.kind === "sender" ? sender : domain).push(v.pick.value);
  const words = part.words.length ? { subject_contains: part.words } : {};
  const rules: RuleMatch[] = [];
  if (sender.length) rules.push({ sender: [...new Set(sender)], ...words });
  if (domain.length) rules.push({ sender_domain: [...new Set(domain)], ...words });
  // With a sender named and none chosen, the words alone would catch far more than said.
  if (!rules.length && part.words.length && !part.senders.length && !part.values.length) {
    rules.push(words);
  }
  return rules;
}

export function draftRules(draft: Draft): RuleMatch[] {
  const rules = new Map<string, RuleMatch>();
  for (const part of draft.parts) {
    for (const match of partRules(part)) rules.set(JSON.stringify(match), match);
  }
  return [...rules.values()];
}

/** The label that exists for a card: the one read, or one with the name typed. */
export function targetOf(draft: Draft, items: CategoryItem[]): CategoryItem | undefined {
  if (draft.slug) return items.find((c) => c.slug === draft.slug);
  return items.find((c) => c.slug !== "other" && fold(c.label) === fold(draft.name));
}

/** The description to show and save, or null when the card changes none. */
export function descriptionOf(draft: Draft, items: CategoryItem[]): string | null {
  const target = targetOf(draft, items);
  const current = target?.hint ?? "";
  if (draft.edited !== null) {
    // Written for a new label, then given the name of one that exists: that one keeps
    // its own words.
    if (draft.slug || !current || draft.editedFor === target?.slug) return draft.edited;
    return draft.edited.trim() ? `${current}; also: ${draft.edited}` : current;
  }
  const more = [...new Set(draft.parts.map((p) => adds(p).trim()))].filter(
    (a) => a && !fold(current).includes(fold(a)),
  );
  if (!more.length) return null;
  return current ? `${current}; also: ${more.join("; ")}` : more.join("; ");
}

/** The switched-off places saving turns on: the label and its category. */
export function turnedOn(draft: Draft, items: CategoryItem[]): CategoryItem[] {
  const target = targetOf(draft, items);
  const parent = items.find((c) => c.slug === (target ? target.parent : draft.parent));
  const off = [parent, target].filter((c): c is CategoryItem => !!c && !c.enabled);
  // The server can know it is off before this page does.
  if (target && !draft.on && off.length === 0) off.push(target);
  return off;
}

/** What the server keeps only once: an address or company without words, else the
 *  whole condition. Each with how to name it. */
function ruleKeys(draft: Draft): [key: string, problem: string][] {
  const picks = draft.parts.flatMap((p) => [
    ...p.senders.flatMap((s) => s.picks),
    ...p.values.map((v) => v.pick),
  ]);
  const twice = (value: string) =>
    `${picks.find((p) => p.value === value)?.name || value} is in two labels. Untick it in one of them.`;
  return draftRules(draft).flatMap((match): [string, string][] => {
    const senders = [...(match.sender ?? []), ...(match.sender_domain ?? [])];
    const words = [...(match.subject_contains ?? []), ...(match.body_contains ?? [])];
    if (!words.length) return senders.map((v) => [v.toLowerCase(), twice(v)]);
    const same = Object.entries(match)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([field, v]) => [field, Array.isArray(v) ? v.map((x) => x.toLowerCase()).sort() : v]);
    const problem = senders.length
      ? twice(senders[0])
      : `Two labels use the same words: ${words.join(", ")}. Remove one of them.`;
    return [[JSON.stringify(same), problem]];
  });
}

/** Why the cards can't be saved as they are, or null. */
export function draftProblem(drafts: Draft[], items: CategoryItem[]): string | null {
  const names = new Set<string>();
  const taken = new Map<string, string>();
  for (const d of drafts) {
    const target = targetOf(d, items);
    if (!target) {
      if (!d.name.trim()) return "Give each new label a name.";
      if (names.has(fold(d.name))) {
        return `Two new labels are called ${d.name.trim()}. Give them different names.`;
      }
      names.add(fold(d.name));
    }
    const label = target?.slug ?? `new:${fold(d.name)}`;
    for (const [key, problem] of ruleKeys(d)) {
      if ((taken.get(key) ?? label) !== label) return problem;
      taken.set(key, label);
    }
    if ((descriptionOf(d, items)?.length ?? 0) > MAX_DESCRIPTION) {
      return `Shorten the description of ${d.name} to ${MAX_DESCRIPTION} characters.`;
    }
    for (const part of d.parts) {
      for (const s of part.senders) {
        if (s.typing && parseSenders(s.typed).bad.length) return "Check the address you typed.";
      }
    }
  }
  return null;
}

/** What Save sends. `places` counts the labels that get something. */
export function saveBody(
  drafts: Draft[],
  items: CategoryItem[],
): { categories: CategoryPatchItem[]; rules: NewRule[]; places: number } {
  const patch = new Map<string, CategoryPatchItem>();
  const add = (item: CategoryPatchItem) =>
    patch.set(item.slug, { ...patch.get(item.slug), ...item });
  const rules = new Map<string, NewRule>();
  const places = new Set<string>();
  const made = new Map<string, string>();
  // Two cards for one label (one was renamed to the other): both descriptions count.
  const describe = (slug: string, hint: string, current: string) => {
    const before = patch.get(slug)?.hint;
    const own = hint.startsWith(`${current}; also: `) ? hint.slice(current.length + 8) : hint;
    const both = before && before !== hint ? `${before}; ${own}` : hint;
    add({ slug, hint: hint ? both : (before ?? "") });
  };
  for (const draft of drafts) {
    const target = targetOf(draft, items);
    const on = turnedOn(draft, items);
    for (const c of on) add({ slug: c.slug, enabled: true });
    const hint = descriptionOf(draft, items)?.trim();
    let slug = target?.slug ?? made.get(fold(draft.name));
    if (!slug) {
      slug = labelSlug(draft.name, [...items.map((c) => c.slug), ...made.values()]);
      made.set(fold(draft.name), slug);
      add({ slug, label: draft.name.trim(), parent: draft.parent, ...(hint ? { hint } : {}) });
      places.add(slug);
    } else if (hint !== undefined && hint !== target?.hint) {
      // "" goes back to the built-in words.
      describe(slug, hint, target?.hint ?? "");
      places.add(slug);
    }
    for (const match of draftRules(draft)) {
      rules.set(JSON.stringify([slug, match]), { match, slug });
      places.add(slug);
    }
    if (on.length) places.add(slug);
  }
  return { categories: [...patch.values()], rules: [...rules.values()], places: places.size };
}

export function saveFailure(err: unknown): DescribedError {
  return describeError(err, {
    action: "save this",
    codes: {
      hint_too_long: `A description is too long. Shorten it to ${MAX_DESCRIPTION} characters. Nothing was saved.`,
      too_many_rules: "You have too many rules. Delete some, then try again. Nothing was saved.",
      too_many_categories:
        "You have too many labels. Delete some, then try again. Nothing was saved.",
      rate_limited: "Too many changes at once. Wait a minute and try again.",
    },
  });
}
