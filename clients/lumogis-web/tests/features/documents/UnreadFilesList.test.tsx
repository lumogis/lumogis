// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ApiError } from "../../../src/api/client";
import { DocumentsPage } from "../../../src/features/documents/DocumentsPage";
import { rowFacts } from "../../../src/features/documents/documentRow";
import { documentsQueryKey } from "../../../src/features/documents/useDocuments";

const server = vi.hoisted(() => ({
  files: [] as Array<Record<string, unknown>>,
  unreadError: null as Error | null,
  deleted: [] as string[],
  family: [] as string[],
  documents: [] as unknown[],
}));
const client = vi.hoisted(() => ({
  getJson: async (path: string) => {
    const url = new URL(path, "http://x");
    if (url.pathname === "/api/v1/me/shell") return { family_with: server.family };
    if (url.pathname === "/api/v1/documents") return { documents: server.documents };
    if (url.pathname === "/api/v1/documents/unread") {
      if (server.unreadError) throw server.unreadError;
      const limit = Number(url.searchParams.get("limit"));
      return { files: server.files.slice(0, limit), has_more: server.files.length > limit };
    }
    throw new Error(`unexpected: ${url.pathname}`);
  },
  delete: async (path: string) => {
    server.deleted.push(path);
    server.files = server.files.filter((f) => !path.endsWith(`/${String(f.id)}`));
  },
}));

vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({
    client,
    user: { role: "user" },
    tokens: { get: () => null, set: () => {}, clear: () => {} },
  }),
}));
vi.mock("../../../src/features/documents/useDocumentsSseInvalidation", () => ({
  useDocumentsSseInvalidation: () => {},
}));

const file = {
  id: 7,
  name: "scan.pdf",
  folder: "",
  area: "upload",
  reason: "no_text",
  size_bytes: 2048,
  noted_at: "2026-06-01T12:00:00Z",
  can_delete: true,
};

let location = "";
function Where(): null {
  location = useLocation().search;
  return null;
}

function show(at = "/documents") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[at]}>
        <DocumentsPage />
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

beforeEach(() => {
  server.files = [];
  server.unreadError = null;
  server.deleted = [];
  server.family = [];
  server.documents = [];
});

describe("Library: files not read", () => {
  it("has no switch while every file was read", async () => {
    show();
    expect(await screen.findByText("No documents yet")).toBeTruthy();
    expect(screen.queryByTestId("documents-shared-filter")).toBeNull();
  });

  it("offers the list with its count, puts it in the address and hides the search", async () => {
    const user = userEvent.setup();
    server.files = [file];
    show();
    await user.click(await screen.findByRole("button", { name: "Not read (1)" }));
    expect(location).toBe("?show=unread");
    expect(await screen.findByTestId("unread-list")).toHaveTextContent("scan.pdf");
    expect(screen.queryByRole("searchbox")).toBeNull();
    await user.click(screen.getByRole("button", { name: "All" }));
    expect(location).toBe("");
  });

  it("says why and where for each file, and offers Delete for own uploads only", async () => {
    server.files = [
      file,
      { ...file, id: 2, name: "big.pdf", area: "library", folder: "Scans", reason: "too_large", can_delete: false },
      { ...file, id: 3, name: "odd.pdf", area: "inbox", reason: "blocked", can_delete: false },
      { ...file, id: 4, name: "bad.pdf", area: "quarantine", reason: "unreadable", can_delete: false },
    ];
    show("/documents?show=unread");
    const rows = within(await screen.findByTestId("unread-list")).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("No text found, for example a photo or a scan.");
    expect(rows[0]).toHaveTextContent("Your upload · 2.0 KB · 1 Jun 2026");
    expect(rows[1]).toHaveTextContent("Too large for Lumogis to read.");
    expect(rows[1]).toHaveTextContent("Library folder / Scans");
    expect(rows[2]).toHaveTextContent("Held back: it contains text that looks like instructions for an AI.");
    expect(rows[2]).toHaveTextContent("Inbox");
    expect(rows[3]).toHaveTextContent("Lumogis couldn't read this file.");
    expect(rows[3]).toHaveTextContent("Set aside from the inbox");
    expect(screen.getAllByRole("button", { name: /^Actions for/ })).toHaveLength(1);
  });

  it("asks before deleting, then reads the list again", async () => {
    const user = userEvent.setup();
    server.files = [file];
    show("/documents?show=unread");
    await user.click(await screen.findByRole("button", { name: "Actions for scan.pdf" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Delete scan.pdf?");
    expect(dialog).toHaveTextContent("The file is removed from Lumogis.");
    expect(server.deleted).toEqual([]);
    // The dialog ignores a press in the first half second.
    await new Promise((r) => setTimeout(r, 600));
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(await screen.findByTestId("unread-empty")).toHaveTextContent(/^Nothing here\.$/);
    expect(server.deleted).toEqual(["/api/v1/documents/unread/7"]);
  });

  it("reaches files beyond the first ones", async () => {
    const user = userEvent.setup();
    server.files = Array.from({ length: 201 }, (_, i) => ({ ...file, id: i + 1, name: `f${i + 1}.pdf` }));
    show("/documents?show=unread");
    expect(await screen.findByText("f200.pdf")).toBeTruthy();
    expect(screen.queryByText("f201.pdf")).toBeNull();
    await user.click(screen.getByText("Show more")); // by text: roles are slow on 200 rows
    expect(await screen.findByText("f201.pdf")).toBeTruthy();
    expect(screen.queryByText("Show more")).toBeNull();
  });

  it("a list that cannot be read shows an error there and leaves the Library alone", async () => {
    const user = userEvent.setup();
    server.unreadError = new ApiError(503, "unread_files_unavailable", "x");
    server.family = ["Ben"];
    show("/documents?show=unread");
    expect(await screen.findByText("Couldn't load this list")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Not read/ })).toBeNull();
    await user.click(await screen.findByRole("button", { name: "All" }));
    expect(await screen.findByText("No documents yet")).toBeTruthy();
  });

  it("is read again when the Library is refreshed, as after an upload", async () => {
    const qc = show("/documents?show=unread");
    expect(await screen.findByTestId("unread-empty")).toBeTruthy();
    server.files = [file];
    await act(() => qc.invalidateQueries({ queryKey: documentsQueryKey }));
    await waitFor(() => expect(screen.getByTestId("unread-list")).toHaveTextContent("scan.pdf"));
  });

  it("a document row shows Core's plain reason, never a technical error", () => {
    const doc = { status: "failed", scope: "personal", indexed_at: null } as never as Parameters<typeof rowFacts>[0];
    const text = (error_message: string | null) => rowFacts({ ...doc, error_message }).status?.text;
    expect(text("Lumogis found no text in this file.")).toBe("Lumogis found no text in this file.");
    expect(text("Traceback: boom")).toBe("Couldn't read this file");
    expect(text(null)).toBe("Couldn't read this file");
  });
});
