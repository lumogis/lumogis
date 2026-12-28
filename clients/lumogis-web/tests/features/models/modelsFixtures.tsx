// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Shared fetch world for the Settings → AI models tests (LUM-1061).

import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import type { ReactElement } from "react";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

export const GB = 1e9;

export function discovery(over: Record<string, unknown> = {}) {
  return {
    local: [
      {
        name: "llama3.2:3b",
        size: 2 * GB,
        display_name: "Llama 3.2 · 3B",
        details: { parameter_size: "3.2B" },
        memory_needed_bytes: 3.07 * GB,
        fit: "fits",
      },
      { name: "llama3.1:8b", size: 4.9 * GB, display_name: "Llama 3.1 · 8B", memory_needed_bytes: 5.97 * GB, fit: "too_big" },
      { name: "qwen3:4b", size: 2.5 * GB, display_name: "Qwen 3 · 4B", memory_needed_bytes: 3.57 * GB, fit: "tight" },
      { name: "nomic-embed-text:latest", size: 0.27 * GB, display_name: "Nomic Embed Text", memory_needed_bytes: 1.3 * GB, fit: "fits" },
    ],
    catalog: [],
    alias_map: { "llama3.2:3b": "llama" },
    embedding_model: "nomic-embed-text",
    default_model: "llama",
    machine_memory_bytes: 8.3 * GB,
    suggestions: [
      { name: "llama3.2:3b", display_name: "Llama 3.2 · 3B", description: "Small and quick. New installs start with this one.", size_bytes: 2 * GB, memory_needed_bytes: 3.07 * GB, fit: "fits", installed: true },
      { name: "qwen3:4b", display_name: "Qwen 3 · 4B", description: "A little larger, and at home in many languages.", size_bytes: 2.5 * GB, memory_needed_bytes: 3.57 * GB, fit: "tight", installed: true },
      { name: "gemma3:4b", display_name: "Gemma 3 · 4B", description: "Can also look at photos you add to a chat.", size_bytes: 3.3 * GB, memory_needed_bytes: 4.37 * GB, fit: "too_big", installed: false },
      { name: "llama3.1:8b", display_name: "Llama 3.1 · 8B", description: "Larger and slower; best on a computer with 16 GB of memory.", size_bytes: 4.9 * GB, memory_needed_bytes: 5.97 * GB, fit: "too_big", installed: true },
    ],
    ...over,
  };
}

export function modelsBody(over: Record<string, unknown> = {}) {
  return {
    models: [
      { id: "llama", label: "Llama 3.2 · 3B", is_local: true, enabled: true, provider: "ollama", accepts_images: false },
      { id: "qwen3", label: "Qwen 3 · 4B", is_local: true, enabled: true, provider: "ollama", accepts_images: false },
      { id: "claude", label: "Claude", is_local: false, enabled: false, provider: "anthropic", accepts_images: true, disabled_reason: "no_credentials" },
    ],
    default_model_id: "llama",
    ...over,
  };
}

export type Level = "local_only" | "allow_lookups" | "allow_cleaned" | "allow_cloud";

export function mePrivacy(effective: Level) {
  return {
    instance: { privacy_mode: effective, privacy_effective: effective },
    user_restriction: "inherit",
    privacy_effective: effective,
    choices:
      effective === "allow_cloud"
        ? ["local_only", "allow_lookups", "allow_cloud"]
        : effective === "allow_lookups"
          ? ["local_only", "allow_lookups"]
          : ["local_only"],
  };
}

export type Call = { method: string; url: string; body: unknown };
export type Route = (url: string, method: string, body: unknown) => Response | null | undefined;

/** A fetch that answers the AI models page's reads with sane defaults; `route` overrides. */
export function makeWorld(role: "admin" | "user", route: Route = () => null, privacy: Level = "local_only") {
  const calls: Call[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (url.includes("/api/v1/auth/me")) return jsonResponse(200, { id: "u1", email: "u1@home.lan", role });
    calls.push({ method, url, body });
    const hit = route(url, method, body);
    if (hit) return hit;
    if (url.includes("/api/v1/admin/ollama/discovery")) return jsonResponse(200, discovery());
    if (url.includes("/api/v1/admin/ollama/pull/jobs/active")) return jsonResponse(200, { job: null });
    if (url.includes("/api/v1/models")) return jsonResponse(200, modelsBody());
    if (url.includes("/api/v1/admin/answer-ratings")) return jsonResponse(200, { models: [] });
    if (url.includes("/api/v1/me/privacy-mode")) return jsonResponse(200, mePrivacy(privacy));
    if (url.includes("/api/v1/me/llm-providers")) {
      return jsonResponse(200, { providers: [], summary: { total: 0, configured: 0, not_configured: 0, by_active_tier: {} } });
    }
    if (url.endsWith("/settings")) {
      return jsonResponse(200, {
        privacy_mode: privacy,
        privacy_effective: privacy,
        reranker_enabled: false,
        reranker_backend_live: "none",
        reranker_pending_restart: false,
      });
    }
    return jsonResponse(404, { detail: "not found" });
  }) as unknown as typeof fetch;
  return { calls, fetchImpl };
}

export function renderInApp(ui: ReactElement, fetchImpl: typeof fetch, route = "/settings/models") {
  seedSignedInDevice("u1");
  globalThis.fetch = fetchImpl;
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  return render(
    <MemoryRouter initialEntries={[route]}>
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        {ui}
      </AuthProvider>
    </MemoryRouter>,
  );
}
