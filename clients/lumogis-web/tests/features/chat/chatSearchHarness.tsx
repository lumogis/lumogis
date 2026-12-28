// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A scripted network for the chat search tests (LUM-1049): `GET /api/v1/conversations/search`
// is answered by `answer(url)`; every request is recorded.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { ApiClient } from "../../../src/api/client";
import type { ConversationSearchHit, ConversationSearchResponse } from "../../../src/api/conversations";
import { AccessTokenStore } from "../../../src/api/tokens";

export function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

export function hit(
  over: Omit<Partial<ConversationSearchHit>, "match"> & { match?: Partial<ConversationSearchHit["match"]> } = {},
): ConversationSearchHit {
  const { match, ...rest } = over;
  return {
    conversation_id: "11111111-1111-4111-8111-111111111111",
    title: "Roof quote",
    summary: "",
    ended_at: "2026-12-01T10:00:00Z",
    scope: "personal",
    is_owner: true,
    share_status: "personal",
    match: { field: "message", message_id: "m-1", role: "assistant", snippet: "the roofer said", highlights: [{ start: 4, end: 10 }], in_other_version: false, ...match },
    ...rest,
  } as ConversationSearchHit;
}

export function searchSetup(answer: (url: URL, call: number) => Response | ConversationSearchResponse) {
  const urls: URL[] = [];
  const fetchImpl = async (input: RequestInfo | URL): Promise<Response> => {
    const url = new URL(String(input), "http://x");
    urls.push(url);
    if (url.pathname !== "/api/v1/conversations/search") throw new Error(`unexpected fetch: ${url.pathname}`);
    const out = answer(url, urls.length);
    return out instanceof Response ? out : json(200, out);
  };
  const client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as unknown as typeof fetch });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrap = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  return { client, qc, urls, wrap };
}
