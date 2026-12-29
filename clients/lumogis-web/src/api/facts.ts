// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What Lumogis knows about you (LUM-1222): the member's own facts, the offers Lumogis noticed
// and the facts others shared. Both switches live on `/me/instructions` (memberInstructions.ts).

import { apiErrorFrom, type ApiClient } from "./client";
import type { components } from "./generated/openapi";

type Schemas = components["schemas"];

export type Fact = Schemas["Fact"];
export type FactSource = Schemas["FactSource"];
export type FactOffer = Schemas["FactOffer"];
export type FactsResponse = Schemas["FactsResponse"];
/** A fact an answer used (stream `lumogis.facts`, saved `fact_refs`). */
export type UsedFact = Schemas["FactRefDTO"];

const BASE = "/api/v1/me/facts";

/** Not in the persisted query cache: every `["me", …]` key is left out. */
export const FACTS_QUERY_KEY = ["me", "facts"] as const;
export const factOffersQueryKey = (conversationId: string) => [...FACTS_QUERY_KEY, "offers", conversationId] as const;

export const fetchFacts = (client: ApiClient): Promise<FactsResponse> => client.getJson<FactsResponse>(BASE);

export const fetchFactOffers = (client: ApiClient, conversationId: string): Promise<Schemas["FactOffersResponse"]> =>
  client.getJson<Schemas["FactOffersResponse"]>(`${BASE}/offers?conversation_id=${encodeURIComponent(conversationId)}`);

/** `id` is made by the page, so a second press makes no second fact. */
export const addFact = (client: ApiClient, id: string, text: string): Promise<Fact> =>
  client.postJson<{ id: string; text: string }, Fact>(BASE, { id, text });

export const patchFact = (client: ApiClient, id: string, patch: { text?: string; shared?: boolean }): Promise<Fact> =>
  client.patchJson<{ text?: string; shared?: boolean }, Fact>(`${BASE}/${encodeURIComponent(id)}`, patch);

export const deleteFact = (client: ApiClient, id: string): Promise<void> =>
  client.delete(`${BASE}/${encodeURIComponent(id)}`);

export const keepOffer = (client: ApiClient, id: string, text?: string): Promise<Fact> =>
  client.postJson<{ text?: string }, Fact>(`${BASE}/${encodeURIComponent(id)}/keep`, text === undefined ? {} : { text });

export async function dismissOffer(client: ApiClient, id: string): Promise<void> {
  const res = await client.fetch(`${BASE}/${encodeURIComponent(id)}/dismiss`, { method: "POST" });
  if (!res.ok) throw await apiErrorFrom(res);
}
