// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-960 — Settings → Names Lumogis won't learn → Household. The list file, its
// validation and its atomic write belong to the server (test_kg_admin_routes.py).

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AdminStopPhrasesView } from "../../../src/features/admin/AdminStopPhrasesView";
import { jsonResponse } from "../../helpers/jsonResponse";

let client: ApiClient;
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client }) }));

function mount(phrases: string[], post?: () => Response) {
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    if (String(url).includes("/kg/stop-entities")) {
      if (init?.method === "POST")
        return post ? post() : jsonResponse(200, { status: "ok", count: 1 });
      return jsonResponse(200, {
        phrases,
        count: phrases.length,
        source_path: "/secret/path/stop.txt",
      });
    }
    return jsonResponse(404, {});
  });
  client = new ApiClient({
    tokens: new AccessTokenStore(),
    fetchImpl: fetchImpl as unknown as typeof fetch,
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AdminStopPhrasesView />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const posts = () =>
    fetchImpl.mock.calls.filter(([, i]) => (i as RequestInit | undefined)?.method === "POST");
  const body = (n = 0) => JSON.parse(String((posts()[n]![1] as RequestInit).body));
  return { posts, body };
}

const many = (n: number) =>
  Array.from({ length: n }, (_, i) => `phrase ${String(i).padStart(2, "0")}`);

describe("AdminStopPhrasesView (LUM-960)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("lists the phrases with a count and never shows the file path", async () => {
    mount(["acme", "total"]);
    expect(await screen.findByText("acme")).toBeInTheDocument();
    expect(screen.getByText("2 names")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/secret\/path/);
  });

  it("with 25 phrases a 'Find a name' filter narrows the list, ignoring case", async () => {
    mount([...many(23), "Acme Corp", "ACTION plan"]);
    const filter = await screen.findByLabelText("Find a name");
    await userEvent.type(filter, "ac");
    expect(screen.getByText("Acme Corp")).toBeInTheDocument();
    expect(screen.getByText("ACTION plan")).toBeInTheDocument();
    expect(screen.queryByText("phrase 01")).toBeNull();
  });

  it("with 5 phrases there is no filter", async () => {
    mount(many(5));
    await screen.findByText("phrase 00");
    expect(screen.queryByLabelText("Find a name")).toBeNull();
  });

  it("Add is disabled for whitespace; otherwise it trims and posts", async () => {
    const { posts, body } = mount(["acme"]);
    const input = await screen.findByLabelText("Name to add");
    const add = screen.getByRole("button", { name: "Add" });
    await userEvent.type(input, "   ");
    expect(add).toBeDisabled();
    await userEvent.type(input, "  new name  ");
    expect(add).toBeEnabled();
    await userEvent.click(add);
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(body()).toEqual({ action: "add", phrase: "new name" });
  });

  it("Remove asks first, then posts remove", async () => {
    const { posts, body } = mount(["acme"]);
    await userEvent.click(await screen.findByRole("button", { name: "Remove acme" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(posts()).toHaveLength(0);
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(body()).toEqual({ action: "remove", phrase: "acme" });
  });

  it("Cancel on the Remove question posts nothing", async () => {
    const { posts } = mount(["acme"]);
    await userEvent.click(await screen.findByRole("button", { name: "Remove acme" }));
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(posts()).toHaveLength(0);
  });

  it("a 400 shows the plain sentence", async () => {
    mount(["acme"], () => jsonResponse(400, { detail: "phrase already in list" }));
    await userEvent.type(await screen.findByLabelText("Name to add"), "acme");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(
      await screen.findByText(
        "The name may already be on the list, or already gone. Reload the list and try again.",
      ),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/phrase already in list/);
  });

  it("a name starting with # is refused before any request", async () => {
    const { posts } = mount(["acme"]);
    await userEvent.type(await screen.findByLabelText("Name to add"), "#hidden");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("A name cannot start with #.")).toBeInTheDocument();
    expect(posts()).toHaveLength(0);
  });

  it("an empty list says so", async () => {
    mount([]);
    expect(await screen.findByText("No household names yet.")).toBeInTheDocument();
  });
});
