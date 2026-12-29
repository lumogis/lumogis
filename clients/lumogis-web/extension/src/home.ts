// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The calls to the household's Lumogis.

import type { Connection } from "./connection";
import type { BrowserStatus, OfferFields } from "./types";

export type HomeCode =
  | "unreachable" | "disconnected" | "rate_limited" | "no_home_model" | "model_error" | "model_unavailable" | "gone";

export class HomeError extends Error {
  constructor(
    readonly code: HomeCode,
    readonly retryAfter = 0,
  ) {
    super(code);
  }
}

export type OfferRequest = { wish: string; title: string; text: string };

export type Home = {
  status: (signal?: AbortSignal) => Promise<BrowserStatus>;
  readOffer: (request: OfferRequest, signal: AbortSignal) => Promise<OfferFields>;
};

/** A search asked for in a chat, as Core hands it over. Checked before use (fromChat.ts). */
export type TakenSearch = { id: string; site: "facebook" | "ebay" | "gumtree"; words: string; max_price: number | null };

export type SearchResult = {
  ending: string;
  offers: Array<{ title: string; price_text: string; price: number | null; links: string[]; warnings: string[] }>;
  left_out: Record<string, number>;
};

export type SearchHome = Home & {
  take: (sites: TakenSearch["site"][], busy: boolean) => Promise<TakenSearch | null>;
  /** Whether the search is still wanted. */
  alive: (id: string, done: number, total: number) => Promise<boolean>;
  result: (id: string, result: SearchResult) => Promise<void>;
};

const STATUS_LIMIT_MS = 15_000;
// Longer than Core waits for a model at home (300 s), so that its answer still arrives.
const READ_LIMIT_MS = 330_000;

async function errorFor(response: Response): Promise<HomeError> {
  const { status } = response;
  if (status === 401) return new HomeError("disconnected");
  if (status === 404) return new HomeError("gone");
  if (status === 429) return new HomeError("rate_limited", Number(response.headers.get("Retry-After")) || 60);
  if (status === 422) return new HomeError("model_error");
  if (status === 409 || status === 502 || status === 503) {
    const body = await response.json().catch(() => null);
    const code = body?.detail?.code;
    if (code === "no_home_model" || code === "model_error" || code === "model_unavailable") return new HomeError(code);
  }
  return new HomeError("unreachable");
}

function isFields(body: unknown): body is OfferFields {
  const f = body as Record<string, unknown> | null;
  return (
    !!f &&
    ["for_sale", "wanted", "rental", "parts_only"].includes(f.kind as string) &&
    ["yes", "small_repair", "no", "not_said"].includes(f.works as string) &&
    (f.total_price === null || typeof f.total_price === "number") &&
    ["already_sold", "fits_wish", "asks_payment_elsewhere", "text_aimed_at_assistants"].every(
      (name) => typeof f[name] === "boolean",
    )
  );
}

export function homeFor({ origin, key }: Connection, fetchImpl: typeof fetch = (...a) => fetch(...a)): SearchHome {
  async function call(path: string, init: RequestInit, limitMs: number, signal?: AbortSignal): Promise<unknown> {
    const limit = AbortSignal.timeout(limitMs);
    let response: Response;
    try {
      response = await fetchImpl(`${origin}/api/v1/browser/${path}`, {
        ...init,
        headers: { Authorization: `Bearer ${key}`, ...init.headers },
        credentials: "omit",
        redirect: "error",
        cache: "no-store",
        signal: signal ? AbortSignal.any([signal, limit]) : limit,
      });
    } catch {
      throw new HomeError("unreachable");
    }
    if (!response.ok) throw await errorFor(response);
    if (response.status === 204) return null;
    return response.json().catch(() => {
      throw new HomeError("unreachable");
    });
  }
  const post = (path: string, body: unknown, signal?: AbortSignal, limitMs = STATUS_LIMIT_MS): Promise<unknown> =>
    call(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, limitMs, signal);
  return {
    async status(signal) {
      const body = (await call("status", { method: "GET" }, STATUS_LIMIT_MS, signal)) as BrowserStatus | null;
      if (typeof body?.api !== "number") throw new HomeError("unreachable");
      return body;
    },
    async readOffer(request, signal) {
      const body = await post("read-offer", request, signal, READ_LIMIT_MS);
      if (!isFields(body)) throw new HomeError("model_error");
      return body;
    },
    async take(sites, busy) {
      const body = (await post("searches/take", { sites, busy })) as { search?: TakenSearch | null } | null;
      return body?.search ?? null;
    },
    async alive(id, done, total) {
      const body = (await post(`searches/${id}/alive`, { done, total })) as { go_on?: unknown } | null;
      return body?.go_on !== false;
    },
    async result(id, result) {
      await post(`searches/${id}/result`, result);
    },
  };
}
