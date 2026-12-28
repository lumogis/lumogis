// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-196 — "Connections" on the entry page. Which entries connect and which items count
// is computed by the server and proven in test_entity_connections_live.py (vacuous-test
// principle); here: rendering, the map gate, errors.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import type { EntityConnection, EntityConnectionsResponse } from "../../../src/api/search";
import {
  EntityConnections,
  MAP_NEEDS_GRAPH,
  connectionWhyLine,
} from "../../../src/features/entities/EntityConnections";
import { jsonResponse } from "../../helpers/jsonResponse";

let shell: { knowledge_graph_on: boolean } | undefined;

vi.mock("../../../src/api/meShell", () => ({ useShellState: () => shell }));
vi.mock("../../../src/auth/AuthProvider", () => ({ useUser: () => ({ id: "u1", role: "user" }) }));

function conn(over: Partial<EntityConnection> & { entity_id: string; name: string }): EntityConnection {
  return {
    type: null,
    kind: "person",
    shared: { document: 1, chat: 0, note: 0 },
    total_shared: 1,
    last_shared_at: null,
    examples: [],
    ...over,
  };
}

const BODY: EntityConnectionsResponse = {
  connections: [
    conn({
      entity_id: "b1",
      name: "Anna Berg",
      kind: "person",
      shared: { document: 2, chat: 1, note: 1 },
      total_shared: 4,
      last_shared_at: "2026-12-03T10:00:00Z",
      examples: [
        { kind: "document", ref_id: "doc 1", title: "Report.pdf", shared_at: "2026-12-03T10:00:00Z" },
        { kind: "chat", ref_id: "s-1", title: "Trip planning", shared_at: "2026-12-02T10:00:00Z" },
        { kind: "note", ref_id: "cap-1", title: "Kickoff", shared_at: "2026-12-01T10:00:00Z" },
      ],
    }),
    conn({ entity_id: "o1", name: "Garage Club", kind: "org", total_shared: 1 }),
  ],
  total: 2,
  truncated: false,
};

function setup(handler: (url: string) => Response, isOwner = true) {
  const fetchImpl = vi.fn(async (url: string) => handler(String(url)));
  const client = new ApiClient({
    tokens: new AccessTokenStore(),
    fetchImpl: fetchImpl as unknown as typeof fetch,
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <EntityConnections entityId="e1" client={client} isOwner={isOwner} entryName="Dr. Meier" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { fetchImpl };
}

describe("EntityConnections", () => {
  beforeEach(() => {
    shell = { knowledge_graph_on: false };
  });

  it("C1 groups rows by kind and links the entry and its example items", async () => {
    const { fetchImpl } = setup(() => jsonResponse(200, BODY));
    expect(
      await screen.findByText("Entries that appear in the same documents, chats or notes as this one."),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Connections" })).toBeInTheDocument();
    expect(String(fetchImpl.mock.calls[0]![0])).toContain("/api/v1/kg/entities/e1/connections?limit=25");

    const headings = screen.getAllByRole("heading", { level: 4 }).map((h) => h.textContent);
    expect(headings).toEqual(["People", "Organisations"]);

    const rows = screen.getAllByTestId("connection-row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByRole("link", { name: "Anna Berg" })).toHaveAttribute(
      "href",
      "/entities/b1",
    );
    expect(within(rows[0]!).getByText(/^Together in 2 documents, 1 chat and 1 note · last found /))
      .toBeInTheDocument();
    expect(within(rows[0]!).getByRole("link", { name: "Report.pdf" })).toHaveAttribute(
      "href",
      "/documents/doc%201",
    );
    expect(within(rows[0]!).getByRole("link", { name: "Trip planning" })).toHaveAttribute(
      "href",
      "/chat/s-1",
    );
    expect(within(rows[0]!).getByRole("link", { name: "Kickoff" })).toHaveAttribute(
      "href",
      "/capture/cap-1",
    );
  });

  it("C1 a 404 renders nothing, not an error state", async () => {
    const { fetchImpl } = setup(() => jsonResponse(404, { detail: { error: "entity_not_found" } }));
    await vi.waitFor(() => expect(fetchImpl).toHaveBeenCalled());
    await vi.waitFor(() => expect(screen.queryByText("Loading…")).toBeNull());
    expect(screen.queryByTestId("entity-connections")).toBeNull();
    expect(screen.queryByText("Couldn't load connections.")).toBeNull();
  });

  it("C2 empty says so and offers no map button or hint", async () => {
    setup(() => jsonResponse(200, { connections: [], total: 0, truncated: false }));
    expect(await screen.findByText("No connections yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show as map" })).toBeNull();
    expect(screen.queryByTestId("graph-off-hint")).toBeNull();
  });

  it("C3 an error offers Try again, which asks again", async () => {
    let calls = 0;
    const user = userEvent.setup();
    setup(() => (++calls === 1 ? jsonResponse(503, { detail: "store_unavailable" }) : jsonResponse(200, BODY)));
    expect(await screen.findByText("Couldn't load connections.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText("Anna Berg", { selector: "a" })).toBeInTheDocument();
    expect(calls).toBe(2);
  });

  it("C4 says when the list is cut", async () => {
    setup(() => jsonResponse(200, { ...BODY, total: 30, truncated: true }));
    expect(await screen.findByText("Showing the 2 strongest of 30 connections.")).toBeInTheDocument();
  });

  it("C5 tells another member's viewer that only shared items count", async () => {
    setup(() => jsonResponse(200, BODY), false);
    expect(await screen.findByText("Only items shared with the household count.")).toBeInTheDocument();
  });

  it("C5 the owner gets no such note", async () => {
    setup(() => jsonResponse(200, BODY));
    await screen.findAllByTestId("connection-row");
    expect(screen.queryByText("Only items shared with the household count.")).toBeNull();
  });

  it("C6 with the graph on, Show as map draws the map and the button reads Hide map", async () => {
    shell = { knowledge_graph_on: true };
    const user = userEvent.setup();
    setup(() => jsonResponse(200, BODY));
    const button = await screen.findByRole("button", { name: "Show as map" });
    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByTestId("connections-map")).toBeNull();
    await user.click(button);
    expect(screen.getByTestId("connections-map")).toBeInTheDocument();
    const hide = screen.getByRole("button", { name: "Hide map" });
    expect(hide).toHaveAttribute("aria-pressed", "true");
    // the list is still there
    expect(screen.getAllByTestId("connection-row")).toHaveLength(2);
  });

  it("C7 with the graph off there is no button, only the hint", async () => {
    shell = { knowledge_graph_on: false };
    setup(() => jsonResponse(200, BODY));
    expect(await screen.findByTestId("graph-off-hint")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show as map" })).toBeNull();
  });

  it("C8 while the shell state is unknown there is neither button nor hint", async () => {
    shell = undefined;
    setup(() => jsonResponse(200, BODY));
    await screen.findAllByTestId("connection-row");
    expect(screen.queryByRole("button", { name: "Show as map" })).toBeNull();
    expect(screen.queryByTestId("graph-off-hint")).toBeNull();
  });

  it("keeps the agreed gate on", () => {
    expect(MAP_NEEDS_GRAPH).toBe(true);
  });
});

describe("connectionWhyLine (C9)", () => {
  const c = (shared: EntityConnection["shared"], last: string | null = null) =>
    conn({ entity_id: "x", name: "X", shared, last_shared_at: last });

  it("one kind", () => {
    expect(connectionWhyLine(c({ document: 1, chat: 0, note: 0 }))).toBe("Together in 1 document");
  });
  it("two kinds join with 'and'", () => {
    expect(connectionWhyLine(c({ document: 2, chat: 1, note: 0 }))).toBe(
      "Together in 2 documents and 1 chat",
    );
  });
  it("three kinds", () => {
    expect(connectionWhyLine(c({ document: 2, chat: 1, note: 1 }))).toBe(
      "Together in 2 documents, 1 chat and 1 note",
    );
  });
  it("adds the date when there is one", () => {
    expect(connectionWhyLine(c({ document: 1, chat: 0, note: 0 }, "2026-12-03T10:00:00Z"))).toMatch(
      /^Together in 1 document · last found .*2026/,
    );
  });
});
