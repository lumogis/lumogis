// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1222 — the used-facts line, the `facts` chunk, the link in Core's answer and the
// offers line on the empty chat page.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { FactOffersLine } from "../../../src/features/_shared/FactOffers";
import { AnswerText } from "../../../src/features/chat/AnswerText";
import { consumeChatStream } from "../../../src/features/chat/ChatStream";
import { FactsUsed } from "../../../src/features/chat/FactsUsed";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

describe("used facts", () => {
  it("names the member's own and another's, with a link to the page", () => {
    render(
      <MemoryRouter>
        <FactsUsed
          facts={[
            { id: "1", text: "My shoe size is 42 wide.", mine: true, shared_by: null },
            { id: "2", text: "I drive on Fridays.", mine: false, shared_by: "Anna" },
          ]}
        />
      </MemoryRouter>,
    );
    const line = screen.getByTestId("facts-used");
    expect(line).toHaveTextContent("From what you told Lumogis: My shoe size is 42 wide.");
    expect(line).toHaveTextContent("From what Anna shared: I drive on Fridays.");
    expect(screen.getByRole("link", { name: "What Lumogis knows about you" })).toHaveAttribute("href", "/settings/facts");
  });

  it("reads lumogis.facts from the stream and drops malformed entries", async () => {
    const chunk = {
      choices: [{ delta: {}, index: 0, finish_reason: null }],
      lumogis: { facts: [{ id: "1", text: "a", mine: true, shared_by: null }, { id: 2 }] },
    };
    const onFacts = vi.fn();
    const body = new Response(`data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`).body;
    await consumeChatStream(body, { onDelta: () => {}, onFacts });
    expect(onFacts).toHaveBeenCalledWith([{ id: "1", text: "a", mine: true, shared_by: null }]);
  });

  it("opens the facts page from Core's answer, and no other relative address", () => {
    render(
      <MemoryRouter>
        <AnswerText text="Change it under [What Lumogis knows about you](/settings/facts). Not [this](/settings/members)." />
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: "What Lumogis knows about you" })).toHaveAttribute("href", "/settings/facts");
    expect(screen.queryByRole("link", { name: "this" })).toBeNull();
  });
});

function withClient(node: ReactNode, offers: number) {
  const fetchImpl = vi.fn(async (input: RequestInfo) => {
    const url = String(input);
    if (url.includes("/api/v1/auth/me")) return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
    if (url.includes("/api/v1/me/facts")) {
      return jsonResponse(200, {
        facts: [],
        offers: Array.from({ length: offers }, (_, i) => ({ id: `o${i}`, text: "x", conversation_id: null, title: null, said_at: "" })),
        can_notice: true,
        limits: { text: 300, facts: 300 },
      });
    }
    return jsonResponse(404, {});
  });
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <AuthProvider client={client} tokens={store} skipRefreshOnMount>
          {node}
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return fetchImpl;
}

describe("offers line on the empty chat page", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    seedSignedInDevice("u1");
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("says how many and links to the page", async () => {
    withClient(<FactOffersLine />, 2);
    expect(await screen.findByTestId("fact-offers-line")).toHaveTextContent("Lumogis noticed 2 things about you. Have a look");
    expect(screen.getByRole("link", { name: "Have a look" })).toHaveAttribute("href", "/settings/facts");
  });

  it("shows nothing without offers", async () => {
    const f = withClient(<FactOffersLine />, 0);
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("/me/facts"))).toBe(true));
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("fact-offers-line")).toBeNull();
  });
});
