// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Partial delete with the real hooks: the refetch of the deleted document answers 404.

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { JSX } from "react";
import { describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { DocumentDetailView } from "../../../src/features/documents/DocumentDetailView";

const DOC = {
  document_id: 5,
  display_name: "notes.txt",
  file_path: "/uploads/u/notes.txt",
  file_type: ".txt",
  chunk_count: 1,
  entity_count: 0,
  scope: "personal",
  status: "indexed",
  indexed_at: null,
  error_message: null,
  file_hash: "h",
  entities: [],
  source_available: true,
};

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

let client: ApiClient;
const tokens = new AccessTokenStore();

vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ client, tokens }),
}));

vi.mock("../../../src/features/documents/useDocumentsSseInvalidation", () => ({
  useDocumentsSseInvalidation: () => {},
}));

describe("DocumentDetailView partial delete", () => {
  it("keeps the notice and retry after the refetch answers 404", async () => {
    let deletes = 0;
    let gone = 0;
    client = new ApiClient({
      tokens,
      fetchImpl: (async (_url: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "DELETE") {
          deletes += 1;
          const partial = deletes === 1;
          return json({ partial, errors: partial ? ["qdrant: down"] : [] });
        }
        if (deletes === 0) return json(DOC);
        gone += 1;
        return json({ detail: "not found" }, 404);
      }) as typeof fetch,
    });
    const user = userEvent.setup();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/documents/5"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailView />} />
            <Route path="/documents" element={<p>library page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.click(await screen.findByRole("button", { name: "More actions for notes.txt" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete document" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await vi.waitFor(() => expect(qc.getQueryState(["documents", 5])?.status).toBe("error"));
    expect(gone).toBe(1);
    expect(screen.getByText("Deletion incomplete:")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Retry cleanup" }));
    expect(await screen.findByText("library page")).toBeInTheDocument();
  });

  it("does not carry the unfinished delete over to another document in the history", async () => {
    const deleted: string[] = [];
    client = new ApiClient({
      tokens,
      fetchImpl: (async (url: RequestInfo | URL, init?: RequestInit) => {
        const id = String(url).match(/documents\/(\d+)/)?.[1] ?? "";
        if (init?.method === "DELETE") {
          deleted.push(id);
          return json({ partial: true, errors: ["qdrant: down"] });
        }
        return json({ ...DOC, document_id: Number(id), display_name: `file${id}.txt` });
      }) as typeof fetch,
    });
    function JumpBack(): JSX.Element {
      const navigate = useNavigate();
      return <button onClick={() => navigate(-2)}>jump back</button>;
    }
    const user = userEvent.setup();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/documents/6", "/documents", "/documents/5"]} initialIndex={2}>
          <JumpBack />
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailView />} />
            <Route path="/documents" element={<p>library page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.click(await screen.findByRole("button", { name: "More actions for file5.txt" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete document" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(await screen.findByRole("button", { name: "Retry cleanup" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "jump back" }));
    expect(await screen.findByRole("button", { name: "More actions for file6.txt" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry cleanup" })).toBeNull();
    expect(deleted).toEqual(["5"]);
  });
});
