// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1018 — the quiet line under the chat box while personal instructions are on.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { PersonalInstructionsHint } from "../../../src/features/_shared/PersonalInstructionsHint";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

function body(active: boolean, answerStyle = "") {
  return {
    about_you: active ? "a" : "",
    answer_style: answerStyle,
    enabled: true,
    active,
    limits: { about_you: 1000, answer_style: 1000 },
    updated_at: null,
  };
}

function mount(answer: () => Response | Promise<Response>) {
  const fetchImpl = vi.fn(async (input: RequestInfo) => {
    const url = String(input);
    if (url.includes("/api/v1/auth/me")) return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
    if (url.includes("/api/v1/me/instructions")) return answer();
    return jsonResponse(404, {});
  });
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
  render(
    <MemoryRouter>
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <PersonalInstructionsHint />
      </AuthProvider>
    </MemoryRouter>,
  );
  return fetchImpl;
}

describe("PersonalInstructionsHint", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    seedSignedInDevice("u1");
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("W10 shows only when the instructions are active", async () => {
    mount(() => jsonResponse(200, body(true)));
    expect(await screen.findByTestId("personal-instructions-hint")).toHaveTextContent("Your personal instructions are on.");
  });

  it("W10 shows nothing when they are off or empty", async () => {
    const f = mount(() => jsonResponse(200, body(false)));
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("/me/instructions"))).toBe(true));
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("personal-instructions-hint")).toBeNull();
  });

  it("W10 shows nothing while loading and nothing when the read fails", async () => {
    mount(() => new Promise<Response>(() => {})); // never answers
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("personal-instructions-hint")).toBeNull();
  });

  it("W10 a failed read never claims they are on", async () => {
    const f = mount(() => new Response("boom", { status: 500 }));
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("/me/instructions"))).toBe(true));
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("personal-instructions-hint")).toBeNull();
  });

  it("W11 links to the answer page when an answer style is sent", async () => {
    mount(() => jsonResponse(200, body(true, "Be brief")));
    expect(await screen.findByRole("link", { name: "Change" })).toHaveAttribute("href", "/settings/instructions");
  });

  it("W11 links to the facts page when only About you or facts are active", async () => {
    mount(() => jsonResponse(200, body(true)));
    expect(await screen.findByRole("link", { name: "Change" })).toHaveAttribute("href", "/settings/facts");
  });
});
