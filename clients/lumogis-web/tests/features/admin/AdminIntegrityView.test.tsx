// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Data check (LUM-970). Finding computation is server-side and proved by the
// pytest suites; here: what the page renders, that nothing is sent before the person
// confirms, and the plain-words errors.

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { AdminIntegrityView } from "../../../src/features/admin/AdminIntegrityView";
import { downloadBlob } from "../../../src/lib/downloadBlob";
import { jsonResponse as json } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

vi.mock("../../../src/lib/downloadBlob", () => ({ downloadBlob: vi.fn() }));

// The device is marked as already reconciled, so the first-sign-in wipe does not
// remove the view's own queries (LUM-886).
beforeEach(() => {
  seedSignedInDevice("admin1");
});
afterEach(() => {
  cleanup();
  vi.mocked(downloadBlob).mockClear();
});

const adminUser = { id: "admin1", email: "a@home.lan", role: "admin" as const };

const KINDS = ["file_untracked", "file_missing", "document_no_vectors", "vectors_orphaned", "checksum_mismatch"];

function summary(over: Record<string, unknown> = {}) {
  return {
    enabled: true,
    schedule: "30 4 * * *",
    running: false,
    last_run: {
      id: 3, mode: "full", trigger: "schedule", started_at: "2026-11-24T04:30:00Z",
      finished_at: "2026-11-24T04:31:00Z", status: "done", error: null,
      counts: { kinds: {}, stats: { deleted_document_files: 0 } },
    },
    open_counts: { file_untracked: 1, file_missing: 1, document_no_vectors: 0, vectors_orphaned: 0, checksum_mismatch: 0 },
    checksum_last_full_pass_at: null,
    ...over,
  };
}

function finding(over: Record<string, unknown> = {}) {
  return {
    id: 1, kind: "file_untracked", area: "uploads", path: "/workspace/uploads/u1/stray.bin", user_id: "u1",
    detail: {}, first_seen_at: "2026-11-24T04:30:00Z", last_seen_at: "2026-11-24T04:30:00Z", resolved_at: null,
    informational: false, actions: ["remove", "download"], actions_note: null, ...over,
  };
}

interface Mock {
  calls: Array<{ method: string; url: string; body: unknown }>;
}

let fetchImpl: typeof fetch;

function install(handlers: {
  summary?: () => Response;
  findings?: (url: string) => Response;
  post?: (url: string, body: unknown) => Response;
}): Mock {
  const mock: Mock = { calls: [] };
  fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (url.includes("/api/v1/auth/me")) return json(200, adminUser);
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    mock.calls.push({ method, url, body });
    if (url.includes("/api/v1/admin/integrity/findings") && method === "GET") {
      return (handlers.findings ?? (() => json(200, { findings: [finding()], next_cursor: null })))(url);
    }
    if (url.endsWith("/api/v1/admin/integrity") && method === "GET") {
      return (handlers.summary ?? (() => json(200, summary())))();
    }
    if (method === "POST") return (handlers.post ?? (() => json(202, { run_id: 4 })))(url, body);
    return json(404, { detail: "not found" });
  }) as typeof fetch;
  return mock;
}

function renderView() {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  return render(
    <MemoryRouter>
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <AdminIntegrityView />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("AdminIntegrityView", () => {
  it("shows the summary, the kind filter with counts and the list", async () => {
    install({});
    renderView();
    expect(await screen.findByText("2 things are out of step. Nothing is changed until you confirm it, one item at a time.")).toBeTruthy();
    expect(screen.getByTestId("integrity-last-run").textContent).toContain("It runs every night.");
    expect(screen.getByRole("button", { name: "All (2)" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Files Lumogis does not know about (1)" })).toBeTruthy();
    expect(await screen.findByTestId("finding-1")).toBeTruthy();
    expect(screen.getByText("This file is on disk, but no document or note points at it.")).toBeTruthy();
  });

  it("filters by kind and asks the server for that kind", async () => {
    const mock = install({});
    renderView();
    await screen.findByTestId("finding-1");
    await userEvent.click(screen.getByRole("button", { name: "Indexed files missing from disk (1)" }));
    await waitFor(() => expect(mock.calls.some((c) => c.url.includes("kind=file_missing"))).toBe(true));
  });

  it("sends nothing until the confirm dialog is accepted, then posts confirm:true", async () => {
    const mock = install({
      post: () => json(200, { finding: finding({ resolved_at: "2026-11-24T05:00:00Z", actions: [] }), result: "moved to integrity-removed/2026-11-24/uploads/u1/stray.bin" }),
    });
    renderView();
    await screen.findByTestId("finding-1");
    await userEvent.click(within(screen.getByTestId("finding-1")).getByRole("button", { name: "Remove" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toContain("stays in backups until you delete that folder");
    expect(mock.calls.filter((c) => c.method === "POST")).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(mock.calls.filter((c) => c.method === "POST")).toHaveLength(1));
    const post = mock.calls.find((c) => c.method === "POST")!;
    expect(post.url).toContain("/findings/1/actions/remove");
    expect(post.body).toEqual({ confirm: true });
    expect(await screen.findByText(/moved to integrity-removed/)).toBeTruthy();
  });

  it("says what a leftover shared copy is and what Remove does to it", async () => {
    install({
      findings: () =>
        json(200, {
          findings: [
            finding({
              kind: "vectors_orphaned", area: "documents", path: "/docs/plan.pdf", actions: ["remove"],
              detail: { source: "file_index", shared_copy: true, published_from: 7, points: 3 },
            }),
            finding({ id: 2, kind: "vectors_orphaned", area: "documents", actions: ["remove"], detail: {} }),
          ],
          next_cursor: null,
        }),
    });
    renderView();
    const shared = await screen.findByTestId("finding-1");
    expect(shared.textContent).toContain("This document is no longer shared, but the household can still find its text.");
    const other = screen.getByTestId("finding-2");
    expect(other.textContent).toContain("This search entry points at something that no longer exists.");

    await userEvent.click(within(shared).getByRole("button", { name: "Remove" }));
    let dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toContain("The shared text is removed from search. The document itself stays with its owner.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());

    await userEvent.click(within(other).getByRole("button", { name: "Remove" }));
    dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toContain("The orphaned search entry is removed. Nothing else is changed.");
  });

  it("says that nothing was removed when the removal failed", async () => {
    install({ post: () => json(503, { error: "purge_failed" }) });
    renderView();
    await screen.findByTestId("finding-1");
    await userEvent.click(within(screen.getByTestId("finding-1")).getByRole("button", { name: "Remove" }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Remove" }));
    expect(await screen.findByText("The document was not removed. Try again.")).toBeTruthy();
  });

  it("sends nothing when the dialog is cancelled", async () => {
    const mock = install({});
    renderView();
    await screen.findByTestId("finding-1");
    await userEvent.click(within(screen.getByTestId("finding-1")).getByRole("button", { name: "Remove" }));
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(mock.calls.filter((c) => c.method === "POST")).toEqual([]);
  });

  it("starts a full check and says so in words when one is already running", async () => {
    let n = 0;
    const mock = install({
      post: () => (n++ === 0 ? json(202, { run_id: 4 }) : json(409, { error: "integrity_check_running" })),
    });
    renderView();
    await screen.findByTestId("finding-1");
    await userEvent.click(screen.getByRole("button", { name: "Run full check" }));
    await waitFor(() => expect(mock.calls.some((c) => c.method === "POST" && JSON.stringify(c.body) === '{"mode":"full"}')).toBe(true));
    await userEvent.click(screen.getByRole("button", { name: "Run full check" }));
    expect(await screen.findByText("A check is already running.")).toBeTruthy();
  });

  it("re-checks the findings on screen", async () => {
    const mock = install({});
    renderView();
    await screen.findByTestId("finding-1");
    await userEvent.click(screen.getByRole("button", { name: "Re-check these" }));
    await waitFor(() => expect(mock.calls.some((c) => c.method === "POST" && JSON.stringify(c.body) === '{"mode":"recheck","finding_ids":[1]}')).toBe(true));
  });

  it("labels inbox and library items informational and shows the changed-file guidance without a fix button", async () => {
    install({
      findings: () =>
        json(200, {
          findings: [
            finding({ id: 2, kind: "file_missing", area: "inbox", informational: true, actions: ["remove"] }),
            finding({ id: 3, kind: "checksum_mismatch", actions: ["download"] }),
          ],
          next_cursor: null,
        }),
    });
    renderView();
    const inbox = await screen.findByTestId("finding-2");
    expect(within(inbox).getByText("Informational")).toBeTruthy();
    expect(within(inbox).getByRole("button", { name: "Remove" })).toBeTruthy();
    const changed = screen.getByTestId("finding-3");
    expect(changed.textContent).toContain("Restore it from a backup (Health and backups)");
    expect(within(changed).queryByRole("button", { name: "Remove" })).toBeNull();
    expect(within(changed).queryByRole("button", { name: "Index again" })).toBeNull();
    expect(within(changed).getByRole("button", { name: "Download" })).toBeTruthy();
  });

  it("shows a note instead of a button when an action is not available", async () => {
    install({
      findings: () =>
        json(200, {
          findings: [finding({ id: 5, kind: "file_missing", actions: [], actions_note: "Only the shared copy is left; unpublish it from Documents." })],
          next_cursor: null,
        }),
    });
    renderView();
    const row = await screen.findByTestId("finding-5");
    expect(row.textContent).toContain("unpublish it from Documents");
    expect(within(row).queryByRole("button")).toBeNull();
  });

  it("shows the deleted-documents line and pages with Show more", async () => {
    install({
      summary: () => json(200, summary({ last_run: { ...summary().last_run, counts: { kinds: {}, stats: { deleted_document_files: 3 } } } })),
      findings: (url) =>
        url.includes("cursor=")
          ? json(200, { findings: [finding({ id: 1 })], next_cursor: null })
          : json(200, { findings: [finding({ id: 2 })], next_cursor: 2 }),
    });
    renderView();
    expect(await screen.findByTestId("integrity-deleted-files")).toBeTruthy();
    expect(screen.getByTestId("integrity-deleted-files").textContent).toBe("3 files of deleted documents are still on disk.");
    await screen.findByTestId("finding-2");
    await userEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByTestId("finding-1")).toBeTruthy();
  });

  it("says the check is unavailable when the summary fails", async () => {
    install({ summary: () => json(503, { error: "integrity_unavailable" }) });
    renderView();
    expect(await screen.findByText("The data check is unavailable right now.")).toBeTruthy();
  });

  it("shows the empty state when nothing is out of step", async () => {
    install({
      summary: () => json(200, summary({ open_counts: Object.fromEntries(KINDS.map((k) => [k, 0])) })),
      findings: () => json(200, { findings: [], next_cursor: null }),
    });
    renderView();
    expect(await screen.findByText("Everything on disk, in the document index and in search agrees.")).toBeTruthy();
    expect(await screen.findByText("Nothing to fix")).toBeTruthy();
  });

  it("keeps Run full check disabled while a check runs", async () => {
    install({ summary: () => json(200, summary({ running: true })) });
    renderView();
    const btn = (await screen.findByRole("button", { name: "Run full check" })) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(screen.getByTestId("integrity-last-run").textContent).toContain("A check is running now.");
  });

  describe("Download CSV", () => {
    const csvResponse = (headers: Record<string, string> = {}) =>
      new Response("id\r\n1\r\n", {
        status: 200,
        headers: { "Content-Type": "text/csv", "X-Lumogis-Export-Rows": "1", ...headers },
      });
    const isCsv = (url: string) => url.includes("findings.csv");
    const localDay = () => {
      const d = new Date();
      const p = (n: number) => String(n).padStart(2, "0");
      return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    };

    it("fetches the page's filter and saves the file under today's name", async () => {
      const mock = install({
        findings: (url) => (isCsv(url) ? csvResponse() : json(200, { findings: [finding()], next_cursor: null })),
      });
      renderView();
      await screen.findByTestId("finding-1");
      await userEvent.click(screen.getByRole("button", { name: "Indexed files missing from disk (1)" }));
      await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
      await waitFor(() => expect(downloadBlob).toHaveBeenCalledTimes(1));
      const csv = mock.calls.find((c) => isCsv(c.url))!;
      expect(csv.url).toContain("/api/v1/admin/integrity/findings.csv?status=open&kind=file_missing");
      expect(vi.mocked(downloadBlob).mock.calls[0]![1]).toBe(`lumogis-data-check-${localDay()}.csv`);
    });

    it("is off when the chosen kind has nothing, and when nothing is out of step", async () => {
      install({
        summary: () =>
          json(200, summary({ open_counts: { file_untracked: 0, file_missing: 2, document_no_vectors: 0, vectors_orphaned: 0, checksum_mismatch: 0 } })),
      });
      renderView();
      await screen.findByTestId("finding-1");
      const button = screen.getByRole("button", { name: "Download CSV" }) as HTMLButtonElement;
      expect(button.disabled).toBe(false);
      await userEvent.click(screen.getByRole("button", { name: "Files Lumogis does not know about (0)" }));
      expect(button.disabled).toBe(true);
      cleanup();
      install({
        summary: () =>
          json(200, summary({ open_counts: { file_untracked: 0, file_missing: 0, document_no_vectors: 0, vectors_orphaned: 0, checksum_mismatch: 0 } })),
        findings: () => json(200, { findings: [], next_cursor: null }),
      });
      renderView();
      await screen.findByText("Nothing to fix");
      expect((screen.getByRole("button", { name: "Download CSV" }) as HTMLButtonElement).disabled).toBe(true);
    });

    it("says when the list was cut, and names the file so", async () => {
      install({
        findings: (url) =>
          isCsv(url) ? csvResponse({ "X-Lumogis-Export-Truncated": "10000" }) : json(200, { findings: [finding()], next_cursor: null }),
      });
      renderView();
      await screen.findByTestId("finding-1");
      await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
      expect(await screen.findByText("The file holds the newest 10,000 items.")).toBeTruthy();
      expect(vi.mocked(downloadBlob).mock.calls[0]![1]).toBe(`lumogis-data-check-${localDay()}-newest-10000.csv`);
    });

    it("says why when Lumogis could not record the export, and saves nothing", async () => {
      install({
        findings: (url) =>
          isCsv(url) ? json(503, { error: "audit_unavailable" }) : json(200, { findings: [finding()], next_cursor: null }),
      });
      renderView();
      await screen.findByTestId("finding-1");
      await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
      expect(await screen.findByText("Lumogis could not record this action, so it did not do it.")).toBeTruthy();
      expect(downloadBlob).not.toHaveBeenCalled();
    });
  });
});
