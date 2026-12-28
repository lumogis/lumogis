// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1145 — labels and rules in the user's own words, and suggestions for missing
// labels. Nothing is stored before `saveOwnWords`.
import { apiErrorFrom, type ApiClient } from "./client";
import type { LikeMail } from "./emailMoves";
import type { CategoryPatchItem, RuleMatch } from "./meEmailLabels";

export interface SenderPick {
  kind: "sender" | "domain";
  value: string;
  /** "" for an address the user wrote. */
  name: string;
  mails: number;
}

export interface Place {
  /** null = a new label. */
  slug: string | null;
  /** It and its category are switched on. */
  on: boolean;
  label: string;
  /** "" when the place is itself a category. */
  parent: string;
  /** Names that have to be looked up; `picks` may be empty. */
  senders: { said: string; picks: SenderPick[] }[];
  /** Addresses and domains the user wrote. */
  values: SenderPick[];
  words: string[];
  about: string;
}

export interface ReadResult {
  places: Place[];
  note: "exception" | null;
}

export interface OlderResult {
  folder: string | null;
  mails: LikeMail[];
  more: boolean;
  checked: boolean;
}

export interface NewRule {
  match: RuleMatch;
  slug: string;
}

export interface SavedRule {
  rule_id: string;
  match: RuleMatch;
  category: string;
}

export interface LabelSuggestion {
  key: string;
  label: string;
  parent: string;
  about: string;
  match: RuleMatch | null;
  mails: number;
  senders: string[];
  /** The full label the sender's mail is in now. */
  from_label: string | null;
}

const BASE = "/api/v1/me/email";

export function readSentence(
  client: ApiClient,
  text: string,
  signal?: AbortSignal,
): Promise<ReadResult> {
  return client.postJson(`${BASE}/own-words/read`, { text }, { signal });
}

export function countMail(client: ApiClient, match: RuleMatch): Promise<{ total: number | null }> {
  return client.postJson(`${BASE}/own-words/count`, { match });
}

export function olderMail(
  client: ApiClient,
  body: { slug: string } & ({ match: RuleMatch } | { key: string }),
): Promise<OlderResult> {
  return client.postJson(`${BASE}/own-words/older`, body);
}

export function saveOwnWords(
  client: ApiClient,
  body: { categories: CategoryPatchItem[]; rules: NewRule[] },
): Promise<{ rules: SavedRule[] }> {
  return client.postJson(`${BASE}/own-words/save`, body);
}

export function getLabelSuggestions(
  client: ApiClient,
): Promise<{ suggestions: LabelSuggestion[] }> {
  return client.getJson(`${BASE}/label-suggestions`);
}

export async function turnDownSuggestion(client: ApiClient, key: string): Promise<void> {
  // 204: there is no body to read.
  const res = await client.fetch(`${BASE}/label-suggestions/turn-down`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key }),
  });
  if (!res.ok) throw await apiErrorFrom(res);
}
