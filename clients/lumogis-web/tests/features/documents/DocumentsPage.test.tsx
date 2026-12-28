// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { type ReactNode } from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { DocumentsPage } from "../../../src/features/documents/DocumentsPage";

function wrapper(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

// The list is read from this fake server: `answer(query)` gives one page.
const server = vi.hoisted(() => ({
  urls: [] as URL[],
  answer: (_query: URLSearchParams): { documents: unknown[]; has_more?: boolean } => ({ documents: [] }),
}));
const client = vi.hoisted(() => ({
  getJson: async (path: string) => {
    const url = new URL(path, "http://x");
    if (url.pathname !== "/api/v1/documents") throw new Error(`unexpected: ${url.pathname}`);
    server.urls.push(url);
    return server.answer(url.searchParams);
  },
}));

vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({
    client,
    tokens: { get: () => null, set: () => {}, clear: () => {} },
  }),
}));

vi.mock("../../../src/features/documents/useDocumentsSseInvalidation", () => ({
  useDocumentsSseInvalidation: () => {},
}));

beforeEach(() => {
  server.urls.length = 0;
  server.answer = () => ({ documents: [] });
});

describe("DocumentsPage", () => {
  it("renders empty state when API returns no documents", async () => {
    render(wrapper(<DocumentsPage />));
    expect(await screen.findByText("No documents yet")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open Notes" })).toBeTruthy();
    expect(screen.queryByRole("searchbox")).toBeNull();
  });

  function mockDocs(documents: Array<Record<string, unknown>>) {
    server.answer = (query) => ({
      documents: query.get("shared") === "true" ? documents.filter((d) => d.share_status === "shared") : documents,
    });
  }

  const base = {
    document_id: 1,
    in_flight_job_id: null,
    display_name: "report.pdf",
    file_path: "/uploads/u/report.pdf",
    file_type: ".pdf",
    chunk_count: 2,
    entity_count: 3,
    scope: "personal",
    status: "indexed",
    indexed_at: "2026-06-01T12:00:00Z",
    error_message: null,
  };

  it("renders a list with one row per document and no table", async () => {
    mockDocs([base, { ...base, document_id: 2, display_name: "two.pdf" }]);
    render(wrapper(<DocumentsPage />));
    const list = await screen.findByTestId("documents-list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("a ready document shows who sees it and the date, and no status", async () => {
    mockDocs([base]);
    render(wrapper(<DocumentsPage />));
    const facts = await screen.findByTestId("document-row-facts");
    expect(facts).toHaveTextContent("Only you");
    expect(facts).toHaveTextContent("Read on 1 Jun 2026");
    const row = screen.getByRole("listitem");
    expect(row).not.toHaveTextContent("Indexed");
    expect(row).not.toHaveTextContent("Entries");
  });

  it("an unknown status reads Reading…", async () => {
    mockDocs([{ ...base, status: "queued" }]);
    render(wrapper(<DocumentsPage />));
    expect(await screen.findByTestId("document-row-facts")).toHaveTextContent("Reading…");
  });

  it("an owner's shared document says Shared with the household (LUM-157)", async () => {
    mockDocs([{ ...base, display_name: "shared.pdf", share_status: "shared", is_owner: true }]);
    render(wrapper(<DocumentsPage />));
    expect(await screen.findByTestId("document-row-facts")).toHaveTextContent("Shared with the household");
  });

  it("a failed document says so in red and does not show its error text", async () => {
    mockDocs([{ ...base, status: "failed", error_message: "Traceback: boom at line 3" }]);
    render(wrapper(<DocumentsPage />));
    const phrase = await screen.findByText("Couldn't read this file");
    expect(phrase.className).toContain("text-destructive");
    expect(screen.queryByText(/Traceback/)).toBeNull();
  });

  it("a row still being read is a listitem with no link", async () => {
    mockDocs([
      { ...base, document_id: null, in_flight_job_id: 5, status: "indexing", indexed_at: null, display_name: "new.pdf" },
    ]);
    render(wrapper(<DocumentsPage />));
    const item = await screen.findByRole("listitem");
    expect(within(item).queryByRole("link")).toBeNull();
    expect(item).toHaveTextContent("Reading…");
  });

  it("a paperless row shows its origin and links to the document", async () => {
    mockDocs([{ ...base, document_id: 9, file_path: "paperless://1/9", display_name: "Invoice" }]);
    render(wrapper(<DocumentsPage />));
    expect(await screen.findByTestId("document-origin")).toHaveTextContent("From paperless");
    expect(screen.getByRole("link")).toHaveAttribute("href", "/documents/9");
  });

  it("filters to shared documents with the All / Shared with the household switch (LUM-157)", async () => {
    const user = userEvent.setup();
    mockDocs([
      { ...base, display_name: "private.pdf", indexed_at: null, share_status: "personal", is_owner: true },
      { ...base, document_id: 2, display_name: "shared.pdf", indexed_at: null, share_status: "shared", is_owner: true },
    ]);

    render(wrapper(<DocumentsPage />));
    expect(await screen.findByText("private.pdf")).toBeTruthy();
    expect(screen.getByText("shared.pdf")).toBeTruthy();

    const filter = screen.getByTestId("documents-shared-filter");
    const shared = within(filter).getByRole("button", { name: "Shared with the household" });
    await user.click(shared);
    expect(await screen.findByText("shared.pdf")).toBeTruthy();
    expect(screen.queryByText("private.pdf")).toBeNull();
    expect(server.urls.at(-1)!.searchParams.get("shared")).toBe("true");
    expect(shared).toHaveAttribute("aria-pressed", "true");

    await user.click(within(screen.getByTestId("documents-shared-filter")).getByRole("button", { name: "All" }));
    expect(await screen.findByText("private.pdf")).toBeTruthy();
    expect(screen.getByText("shared.pdf")).toBeTruthy();
  });

  it("W10 an empty search or filter keeps the controls", async () => {
    const user = userEvent.setup();
    server.answer = (query) => ({ documents: query.has("q") || query.has("shared") ? [] : [base] });
    render(wrapper(<DocumentsPage />));
    await screen.findByTestId("documents-list");
    await user.click(screen.getByRole("button", { name: "Shared with the household" }));
    expect(await screen.findByTestId("documents-no-match")).toHaveTextContent("No documents match.");
    await user.click(screen.getByRole("button", { name: "All" }));
    await user.type(screen.getByRole("searchbox", { name: "Search documents by name" }), "zzz");
    await waitFor(() => expect(server.urls.at(-1)!.searchParams.get("q")).toBe("zzz"));
    expect(await screen.findByTestId("documents-no-match")).toBeTruthy();
    expect(screen.getByRole("searchbox")).toHaveValue("zzz");
    expect(screen.getByTestId("documents-shared-filter")).toBeTruthy();
    expect(screen.queryByText("No documents yet")).toBeNull();
  });

  it("W8 Show more asks for the next page and lists each document once", async () => {
    const user = userEvent.setup();
    server.answer = (query) =>
      query.get("offset") === "50"
        ? { documents: [base, { ...base, document_id: 2, display_name: "older.pdf" }], has_more: false }
        : { documents: [base], has_more: true };
    render(wrapper(<DocumentsPage />));
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    expect(await screen.findByText("older.pdf")).toBeTruthy();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(server.urls[0]!.searchParams.get("limit")).toBe("50");
  });

  it("a failed Show more says so and can be tried again", async () => {
    const user = userEvent.setup();
    let fail = true;
    server.answer = (query) => {
      if (query.get("offset") !== "50") return { documents: [base], has_more: true };
      if (fail) throw new Error("503");
      return { documents: [{ ...base, document_id: 2, display_name: "older.pdf" }], has_more: false };
    };
    render(wrapper(<DocumentsPage />));
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load more documents.");
    fail = false;
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("older.pdf")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("W10 the list is asked again while a file is being read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockDocs([{ ...base, status: "indexing" }]);
    render(wrapper(<DocumentsPage />));
    await screen.findByTestId("documents-list");
    const before = server.urls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(server.urls.length).toBeGreaterThan(before);
    vi.useRealTimers();
  });
});
