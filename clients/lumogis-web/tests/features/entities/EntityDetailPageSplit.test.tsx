// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-968 — after the owner splits an entry the page refreshes (which remounts the card),
// so the "Split off …" line must live outside the card and survive it.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { EntityDetailPage } from "../../../src/features/entities/EntityDetailPage";
import { jsonResponse } from "../../helpers/jsonResponse";

let client: ApiClient;
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ client }),
}));

const CARD = {
  entity_id: "e1",
  name: "Peter",
  type: "PERSON",
  aliases: ["Pete"],
  summary: null,
  sources: [],
  scope: "personal",
  owner_user_id: null,
  share_status: "personal",
  is_owner: true,
  version: 3,
};

const SUGGESTIONS = {
  groups: [],
  ungrouped: [
    {
      kind: "document",
      ref_id: "1",
      title: "Letter",
      mentioned_at: "2026-12-01T10:00:00Z",
      relation_id: 7,
    },
    {
      kind: "document",
      ref_id: "2",
      title: "Invoice",
      mentioned_at: "2026-12-02T10:00:00Z",
      relation_id: 8,
    },
  ],
  total: 2,
  truncated: false,
};

function mount(searchReady: boolean) {
  const answer = {
    original: { ...CARD, version: 4 },
    new: { ...CARD, entity_id: "e9", name: "Peter K", version: 1 },
    moved: 1,
    shared_copy: false,
    search_ready: searchReady,
  };
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.endsWith("/split") && init?.method === "POST") return jsonResponse(200, answer);
    if (u.includes("/split-suggestions")) return jsonResponse(200, SUGGESTIONS);
    if (u.includes("/history")) return jsonResponse(200, { items: [] });
    if (u.includes("/connections")) {
      return jsonResponse(200, { connections: [], total: 0, truncated: false });
    }
    if (u.includes("/me/shell")) return jsonResponse(200, { knowledge_graph_on: false });
    if (u.includes("/mentions")) {
      return jsonResponse(200, { mentions: [], counts: { document: 0, chat: 0, ai_tool: 0 }, total: 0 });
    }
    if (u.includes("/api/v1/kg/entities/e1")) return jsonResponse(200, CARD);
    return jsonResponse(404, { detail: "not found" });
  });
  client = new ApiClient({
    tokens: new AccessTokenStore(),
    fetchImpl: fetchImpl as unknown as typeof fetch,
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/entities/e1"]}>
        <div id="root" />
        <Routes>
          <Route path="/entities/:entityId" element={<EntityDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return fetchImpl;
}

async function splitOnePage() {
  await userEvent.click(await screen.findByRole("button", { name: /^This is wrong…/ }));
  await userEvent.click(await screen.findByRole("menuitem", { name: "These are two different…" }));
  await userEvent.click(await screen.findByRole("checkbox", { name: "Letter" }));
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  await userEvent.type(screen.getByLabelText("Name of the new entry"), "Peter K");
  await userEvent.click(screen.getByRole("button", { name: "Split" }));
}

describe("EntityDetailPage — split (LUM-968)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("W1 keeps the success line and its link after the card remounts", async () => {
    const fetchImpl = mount(true);
    await splitOnePage();
    const line = await screen.findByTestId("entity-split-done");
    expect(line).toHaveTextContent("Split off “Peter K”");
    expect(screen.getByRole("link", { name: "Open the new entry" })).toHaveAttribute(
      "href",
      "/entities/e9",
    );
    // the refresh refetched the card (the panel remounted) and the line is still there
    await waitFor(() =>
      expect(
        fetchImpl.mock.calls.filter(([u]) => String(u).endsWith("/api/v1/kg/entities/e1")).length,
      ).toBeGreaterThanOrEqual(2),
    );
    expect(screen.getByTestId("entity-split-done")).toBeInTheDocument();
    expect(line).not.toHaveTextContent("Search by meaning");
  });

  it("W2 adds the search note only when the new entry is not in search yet", async () => {
    mount(false);
    await splitOnePage();
    expect(await screen.findByTestId("entity-split-done")).toHaveTextContent(
      "Search by meaning will find it after you next change its names.",
    );
  });
});
