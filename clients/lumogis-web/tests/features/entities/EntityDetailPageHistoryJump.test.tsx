// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Following a connection and pressing Back reuses the page for another entry. An open
// dialog must not follow: its typed names would be saved on the other entry.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { EntityDetailPage } from "../../../src/features/entities/EntityDetailPage";
import { jsonResponse } from "../../helpers/jsonResponse";

let client: ApiClient;
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ client }),
}));

const card = (id: string, name: string) => ({
  entity_id: id,
  name,
  type: "PERSON",
  aliases: [],
  summary: null,
  sources: [],
  scope: "personal",
  owner_user_id: null,
  share_status: "personal",
  is_owner: true,
  version: 1,
});

it("closes Edit names when the browser goes back to another entry", async () => {
  const fetchImpl = vi.fn(async (url: string) => {
    const u = String(url);
    if (u.includes("/history")) return jsonResponse(200, { items: [] });
    if (u.includes("/connections")) return jsonResponse(200, { connections: [], total: 0, truncated: false });
    if (u.includes("/me/shell")) return jsonResponse(200, { knowledge_graph_on: false });
    if (u.includes("/mentions")) {
      return jsonResponse(200, { mentions: [], counts: { document: 0, chat: 0, ai_tool: 0 }, total: 0 });
    }
    if (u.includes("/api/v1/kg/entities/a")) return jsonResponse(200, card("a", "Anna"));
    if (u.includes("/api/v1/kg/entities/b")) return jsonResponse(200, card("b", "Bernd"));
    return jsonResponse(404, { detail: "not found" });
  });
  client = new ApiClient({
    tokens: new AccessTokenStore(),
    fetchImpl: fetchImpl as unknown as typeof fetch,
  });
  const router = createMemoryRouter([{ path: "/entities/:entityId", element: <EntityDetailPage /> }], {
    initialEntries: ["/entities/a", "/entities/b"],
    initialIndex: 1,
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await screen.findByRole("heading", { name: "Bernd", level: 1 });
  await userEvent.click(await screen.findByRole("button", { name: "Edit names" }));
  expect(await screen.findByRole("dialog")).toBeInTheDocument();

  await act(() => router.navigate(-1));

  await screen.findByRole("heading", { name: "Anna", level: 1, hidden: true });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});
