// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// A client that answers the map's two routes and records what was saved.

import { vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { KnowledgeMapResponse } from "../../../src/api/knowledgeMap";
import { AccessTokenStore } from "../../../src/api/tokens";
import { jsonResponse } from "../../helpers/jsonResponse";

export function mapClient(body: () => KnowledgeMapResponse | number, putStatus = 204) {
  const puts: Array<{ places: Array<{ id: string; x: number; y: number }>; replace: boolean }> = [];
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      puts.push(JSON.parse(String(init.body)));
      return new Response(null, { status: putStatus });
    }
    if (!String(url).endsWith("/api/v1/kg/map")) return jsonResponse(404, {});
    const answer = body();
    return typeof answer === "number" ? jsonResponse(answer, { detail: { error: "store_unavailable" } }) : jsonResponse(200, answer);
  });
  const client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as unknown as typeof fetch });
  return { client, puts, fetchImpl };
}
