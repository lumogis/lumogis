// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ApiError } from "../../../src/api/client";
import { DocumentDetailView } from "../../../src/features/documents/DocumentDetailView";

const deleteMutate = vi.fn();
const reingestMutate = vi.fn();
let deleteMutationIsPending = false;
const downloadMutate = vi.fn();
let downloadState: { isPending: boolean; error: Error | null } = { isPending: false, error: null };

vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({
    client: {},
    tokens: { get: () => null, set: () => {}, clear: () => {} },
  }),
}));

vi.mock("../../../src/features/documents/useDocumentsSseInvalidation", () => ({
  useDocumentsSseInvalidation: () => {},
}));

const shareMutate = vi.fn();
const unshareMutate = vi.fn();

vi.mock("../../../src/features/documents/useDocuments", () => ({
  useDocument: vi.fn(),
  useDeleteDocument: () => ({ mutateAsync: deleteMutate, isPending: deleteMutationIsPending }),
  useReingestDocument: () => ({ mutateAsync: reingestMutate }),
  useDownloadOriginal: () => ({ mutate: downloadMutate, ...downloadState }),
  useShareDocument: () => ({ mutateAsync: shareMutate, isPending: false }),
  useUnshareDocument: () => ({ mutateAsync: unshareMutate, isPending: false }),
  shareStatusLabel: (s: string | undefined) => s ?? "Personal",
  statusLabel: (s: string) => s,
}));

import { useDocument } from "../../../src/features/documents/useDocuments";

const BASE_DOC = {
  document_id: 5,
  display_name: "notes.txt",
  file_path: "/uploads/u/notes.txt",
  file_type: ".txt",
  chunk_count: 1,
  entity_count: 0,
  scope: "personal" as const,
  status: "indexed" as const,
  indexed_at: null,
  error_message: null,
  file_hash: "h",
  entities: [],
  source_available: true,
};

// Delete is last in the "…" menu and confirmed in an AlertDialog.
async function deleteViaMenu(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "More actions for notes.txt" }));
  await user.click(await screen.findByRole("menuitem", { name: "Delete document" }));
  const dialog = await screen.findByRole("alertdialog");
  await user.click(within(dialog).getByRole("button", { name: "Delete" }));
}

function renderDetail() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/documents/5"]}>
        <Routes>
          <Route path="/documents/:documentId" element={<DocumentDetailView />} />
          <Route path="/documents" element={<p>library page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("DocumentDetailView", () => {
  beforeEach(() => {
    deleteMutate.mockReset();
    reingestMutate.mockReset();
    shareMutate.mockReset();
    unshareMutate.mockReset();
    deleteMutationIsPending = false;
    downloadMutate.mockReset();
    downloadState = { isPending: false, error: null };
    vi.mocked(useDocument).mockReturnValue({
      data: BASE_DOC,
      isLoading: false,
      error: null,
    } as unknown as ReturnType<typeof useDocument>);
  });

  it("shows delete confirm and calls delete mutation", async () => {
    deleteMutate.mockResolvedValue({ deleted: true, partial: false, document_id: 5, errors: [] });

    const user = userEvent.setup();
    renderDetail();

    await deleteViaMenu(user);
    expect(deleteMutate).toHaveBeenCalledWith(5);
  });

  it("Cancel in the delete confirm does nothing", async () => {
    const user = userEvent.setup();
    renderDetail();

    await user.click(await screen.findByRole("button", { name: "More actions for notes.txt" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete document" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("deleted permanently");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(deleteMutate).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  });

  it("Delete is the last item in the menu and 'Force re-ingest' is now 'Read again'", async () => {
    const user = userEvent.setup();
    renderDetail();

    await user.click(await screen.findByRole("button", { name: "More actions for notes.txt" }));
    const items = (await screen.findAllByRole("menuitem")).map((el) => el.textContent);
    expect(items).toEqual(["Check for changes", "Read again", "Delete document"]);
    expect(screen.queryByText(/force re-ingest/i)).toBeNull();
  });

  it("'Read again' forces a re-ingest; 'Check for changes' does not", async () => {
    reingestMutate.mockResolvedValue({ job_id: 9 });
    const user = userEvent.setup();
    renderDetail();

    await user.click(await screen.findByRole("button", { name: "More actions for notes.txt" }));
    await user.click(await screen.findByRole("menuitem", { name: "Read again" }));
    expect(reingestMutate).toHaveBeenCalledWith({ documentId: 5, force: true });

    await user.click(screen.getByRole("button", { name: "More actions for notes.txt" }));
    await user.click(await screen.findByRole("menuitem", { name: "Check for changes" }));
    expect(reingestMutate).toHaveBeenLastCalledWith({ documentId: 5, force: false });
  });

  async function fromMenu(user: ReturnType<typeof userEvent.setup>, item: string) {
    await user.click(await screen.findByRole("button", { name: "More actions for notes.txt" }));
    await user.click(await screen.findByRole("menuitem", { name: item }));
  }

  it.each(["Read again", "Check for changes"])("a failed '%s' says so, and a new try clears it", async (item) => {
    reingestMutate.mockRejectedValueOnce(new ApiError(409, JSON.stringify({ detail: { error: "source_unavailable" } })));
    const user = userEvent.setup();
    renderDetail();

    await fromMenu(user, item);
    expect(await screen.findByRole("alert")).toHaveTextContent("Lumogis couldn't read this file on the server.");

    reingestMutate.mockResolvedValue({ job_id: 9 });
    await fromMenu(user, item);
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("a re-read on a lost connection says so", async () => {
    reingestMutate.mockRejectedValue(new TypeError("Failed to fetch"));
    const user = userEvent.setup();
    renderDetail();

    await fromMenu(user, "Read again");

    expect(await screen.findByRole("alert")).toHaveTextContent(/connection/i);
  });

  it("keeps the raw file path in a collapsed Details", async () => {
    const user = userEvent.setup();
    renderDetail();

    await screen.findByRole("heading", { name: "notes.txt" });
    expect(screen.queryByText(/\/uploads\/u\/notes\.txt/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Details" }));
    expect(await screen.findByTitle("#5 · /uploads/u/notes.txt")).toBeTruthy();
  });

  it("explains instead of offering a re-read when the source file is gone", async () => {
    vi.mocked(useDocument).mockReturnValue({
      data: { ...BASE_DOC, source_available: false },
      isLoading: false,
      error: null,
    } as unknown as ReturnType<typeof useDocument>);
    const user = userEvent.setup();
    renderDetail();

    expect(await screen.findByText(/no longer on disk/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "More actions for notes.txt" }));
    const items = (await screen.findAllByRole("menuitem")).map((el) => el.textContent);
    expect(items).toEqual(["Delete document"]);
  });

  it("shows an error state when the document is not found", async () => {
    vi.mocked(useDocument).mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error("nope"),
    } as unknown as ReturnType<typeof useDocument>);
    renderDetail();
    expect(await screen.findByText("Document not found")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Back to library" })).toBeTruthy();
  });

  it("shows failed status and error message", async () => {
    vi.mocked(useDocument).mockReturnValue({
      data: { ...BASE_DOC, status: "failed", error_message: "Ingest failed", source_available: false },
      isLoading: false,
      error: null,
    } as unknown as ReturnType<typeof useDocument>);

    renderDetail();
    expect(await screen.findByText("failed")).toBeTruthy();
    expect(screen.getByText("Ingest failed")).toBeTruthy();
  });

  // LUM-500 partial-failure UX tests

  it("does not navigate away on partial delete — shows banner and retry button", async () => {
    deleteMutate.mockResolvedValue({
      deleted: true,
      partial: true,
      document_id: 5,
      errors: ["qdrant: attempt 3/3 failed: connection refused"],
    });

    const user = userEvent.setup();
    renderDetail();
    await deleteViaMenu(user);

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry cleanup" })).toBeTruthy();
    // Page should NOT have navigated — document heading still visible.
    expect(screen.getByText("notes.txt")).toBeTruthy();
  });

  it("shows qdrant-specific error message on qdrant arm failure", async () => {
    deleteMutate.mockResolvedValue({
      deleted: true,
      partial: true,
      document_id: 5,
      errors: ["qdrant: attempt 3/3 failed: timeout"],
    });

    const user = userEvent.setup();
    renderDetail();
    await deleteViaMenu(user);

    expect(
      await screen.findByText("Search index copies of this document may still exist."),
    ).toBeTruthy();
  });

  it("shows graph-specific error message on graph arm failure", async () => {
    deleteMutate.mockResolvedValue({
      deleted: true,
      partial: true,
      document_id: 5,
      errors: ["graph: attempt 3/3 failed: falkordb unreachable"],
    });

    const user = userEvent.setup();
    renderDetail();
    await deleteViaMenu(user);

    expect(
      await screen.findByText("Entries learned from this document may still be listed in What Lumogis knows."),
    ).toBeTruthy();
  });

  it("navigates away after successful retry", async () => {
    deleteMutate
      .mockResolvedValueOnce({
        deleted: true,
        partial: true,
        document_id: 5,
        errors: ["qdrant: attempt 3/3 failed: timeout"],
      })
      .mockResolvedValueOnce({ deleted: true, partial: false, document_id: 5, errors: [] });

    const user = userEvent.setup();
    renderDetail();
    await deleteViaMenu(user);
    await screen.findByRole("button", { name: "Retry cleanup" });

    await user.click(screen.getByRole("button", { name: "Retry cleanup" }));
    // After successful retry the component navigates; heading unmounts.
    expect(screen.queryByText("notes.txt")).toBeNull();
  });

  it("renders owner share toggle on the detail view (LUM-157)", async () => {
    vi.mocked(useDocument).mockReturnValue({
      data: { ...BASE_DOC, share_status: "personal", is_owner: true },
      isLoading: false,
      error: null,
    } as unknown as ReturnType<typeof useDocument>);

    renderDetail();
    expect(await screen.findByTestId("share-toggle")).toBeTruthy();
  });

  it("renders read-only share indicator for a non-owner (LUM-157)", async () => {
    vi.mocked(useDocument).mockReturnValue({
      data: {
        ...BASE_DOC,
        scope: "shared",
        share_status: "shared",
        is_owner: false,
      },
      isLoading: false,
      error: null,
    } as unknown as ReturnType<typeof useDocument>);

    renderDetail();
    expect(await screen.findByTestId("share-indicator")).toBeTruthy();
    expect(screen.queryByTestId("share-toggle")).toBeNull();
  });

  it("shows escalation copy when retry also returns partial", async () => {
    deleteMutate.mockResolvedValue({
      deleted: true,
      partial: true,
      document_id: 5,
      errors: ["qdrant: attempt 3/3 failed: timeout"],
    });

    const user = userEvent.setup();
    renderDetail();
    await deleteViaMenu(user);
    await screen.findByRole("button", { name: "Retry cleanup" });
    await user.click(screen.getByRole("button", { name: "Retry cleanup" }));

    expect(
      await screen.findByText(/contact your administrator/i),
    ).toBeTruthy();
    expect(screen.getByText(/reference: document #5/i)).toBeTruthy();
  });

  // LUM-1030 W7: "Ask about this document" opens a new chat with the document attached.
  it("shows Ask about this document when the document has passages, and it opens a chat with it attached", async () => {
    const user = userEvent.setup();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    let state: unknown = null;
    function Chat(): JSX.Element {
      state = useLocation().state;
      return <p data-testid="chat-route">chat</p>;
    }
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/documents/5"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailView />} />
          <Route path="/documents" element={<p>library page</p>} />
            <Route path="/chat" element={<Chat />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.click(await screen.findByTestId("document-ask"));
    expect(await screen.findByTestId("chat-route")).toBeInTheDocument();
    expect(state).toEqual({ newChat: true, attachDocumentId: 5 });
  });

  it("hides Ask about this document while the document has no passages yet", async () => {
    vi.mocked(useDocument).mockReturnValue({
      data: { ...BASE_DOC, chunk_count: 0 },
      isLoading: false,
      error: null,
    } as unknown as ReturnType<typeof useDocument>);
    renderDetail();
    await screen.findByTestId("document-detail");
    expect(screen.queryByTestId("document-ask")).toBeNull();
  });

  it("an address that is not a plain document id shows the invalid-id state, not document 5", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/documents/5abc"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailView />} />
          <Route path="/documents" element={<p>library page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Invalid document id.")).toBeInTheDocument();
  });

  // A delete that failed says so

  it("stays and says so when nothing was deleted; a new try clears it and leaves", async () => {
    deleteMutate.mockRejectedValueOnce(
      new ApiError(503, JSON.stringify({ detail: { error: "document_delete_unavailable" } })),
    );
    let finish!: (value: unknown) => void;
    deleteMutate.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
    const user = userEvent.setup();
    renderDetail();

    await deleteViaMenu(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Lumogis couldn't delete this document. Part of Lumogis is starting or unavailable.",
    );
    expect(screen.queryByText("library page")).toBeNull();

    await deleteViaMenu(user);
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    finish({ deleted: true, partial: false, document_id: 5, errors: [] });
    expect(await screen.findByText("library page")).toBeTruthy();
  });

  it.each([
    ["in_family_folder", "This document is in the family folder. Move or delete the file there instead."],
    ["in_library_folder", "This document follows a library folder. Delete the file there instead."],
  ])("says where to delete a document refused as %s", async (error, sentence) => {
    deleteMutate.mockRejectedValue(
      new ApiError(409, JSON.stringify({ detail: { error, message: sentence } })),
    );
    const user = userEvent.setup();
    renderDetail();

    await deleteViaMenu(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
  });

  it("does not carry a partial deletion over to another document", async () => {
    vi.mocked(useDocument).mockImplementation(
      (_client, id) =>
        ({
          data: { ...BASE_DOC, document_id: id, display_name: id === 5 ? "notes.txt" : "other.txt" },
          isLoading: false,
          error: null,
        }) as unknown as ReturnType<typeof useDocument>,
    );
    deleteMutate.mockResolvedValue({ deleted: true, partial: true, document_id: 5, errors: ["qdrant: down"] });

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={["/documents/5"]}>
          <Link to="/documents/6">go to other</Link>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailView />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await deleteViaMenu(user);
    expect(await screen.findByText("Deletion incomplete:")).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "go to other" }));
    expect(await screen.findByRole("button", { name: "More actions for other.txt" })).toBeInTheDocument();
    expect(screen.queryByText("Deletion incomplete:")).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry cleanup" })).toBeNull();
    expect(deleteMutate.mock.calls).toEqual([[5]]);
  });

  // LUM-930: the file, for everyone who can see the document.
  const showDoc = (changes: object) =>
    vi.mocked(useDocument).mockReturnValue({
      data: { ...BASE_DOC, ...changes },
      isLoading: false,
      error: null,
    } as unknown as ReturnType<typeof useDocument>);

  it.each([true, false])("offers Download original (is_owner %s)", async (is_owner) => {
    showDoc({ is_owner, scope: is_owner ? "personal" : "shared" });
    const user = userEvent.setup();
    renderDetail();

    await user.click(await screen.findByRole("button", { name: "Download original" }));
    expect(downloadMutate).toHaveBeenCalledWith({ documentId: 5, fallbackName: "notes.txt" });
  });

  it.each([
    ["the file is not on disk", { source_available: false }],
    ["it is a Paperless document", { file_path: "paperless://1/documents/42" }],
  ])("offers no download when %s", async (_why, changes) => {
    showDoc(changes);
    renderDetail();

    await screen.findByTestId("document-detail");
    expect(screen.queryByRole("button", { name: "Download original" })).toBeNull();
  });

  it("is disabled while the file is downloading", async () => {
    downloadState = { isPending: true, error: null };
    const user = userEvent.setup();
    renderDetail();

    const button = await screen.findByRole("button", { name: "Downloading…" });
    expect(button).toBeDisabled();
    await user.click(button);
    expect(downloadMutate).not.toHaveBeenCalled();
  });

  it("says that the file could not be read", async () => {
    downloadState = {
      isPending: false,
      error: new ApiError(404, JSON.stringify({ detail: { error: "source_unavailable" } })),
    };
    renderDetail();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Lumogis couldn't read this file on the server. It may have been moved or deleted.",
    );
  });
});

describe("DocumentDetailView in the family folder (LUM-893)", () => {
  it("says how to take the document out instead of offering the share switch", () => {
    vi.mocked(useDocument).mockReturnValue({
      data: { ...BASE_DOC, share_status: "shared", is_owner: true, in_family_folder: true },
      isLoading: false,
      error: null,
    } as never);
    renderDetail();
    expect(screen.getByTestId("in-family-folder")).toHaveTextContent(
      "In the family folder. To take it out, move or delete the file there.",
    );
    expect(screen.queryByRole("switch")).toBeNull();
  });
});
