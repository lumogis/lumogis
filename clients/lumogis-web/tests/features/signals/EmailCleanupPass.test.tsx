// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-646 — EmailCleanupPass: start a date-range pass, poll progress, approve moving
// categories into folders, undo, and the separate spam-folder empty (trash-gated,
// disabled while a job is active).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { EmailCleanupPass } from "../../../src/features/signals/EmailCleanupPass";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

// LUM-886: this suite mounts a real AuthProvider; mark the device as already reconciled so the
// first-sign-in wipe does not remove the view's own queries.
beforeEach(() => {
  seedSignedInDevice("u1");
});

const READY_JOB = {
  job_id: "job-1",
  undoable: true,
  state: "ready",
  kind: "window",
  progress: 1,
  window: { start: "2024-01-01", end: "2024-01-31" },
  counts: { scanned: 40, classified: 40, labeled: 40, executed: 0 },
  proposals: [
    { category: "promotional_bulk", label: "Promotional / bulk", count: 12, label_visible: true, can_label: true, can_move: true },
    { category: "bills_finance", label: "Bills & finance", count: 3, label_visible: true, can_label: true, can_move: true },
    { category: "other", label: "Other", count: 2, label_visible: true, can_label: false, can_move: false },
  ],
};

const BACKFILLING_JOB = { job_id: "job-1", undoable: true, state: "backfilling", kind: "window", progress: 0.4, counts: { scanned: 20, classified: 20, labeled: 20, executed: 0 }, proposals: [] };

function renderView(fetchImpl: typeof fetch, labelVisible = true) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  return render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <EmailCleanupPass sourceId="src-1" labelVisible={labelVisible} />
    </AuthProvider>,
  );
}

interface MockOpts {
  /** The job a start creates. */
  job?: unknown;
  /** The job the mailbox already has when the page opens. */
  existing?: unknown;
  /** Refuse a start because another device opened this job meanwhile. */
  startRefusedBy?: unknown;
  /** Refuse an approval because the mailbox's job is another one by now. */
  approveRefusedBy?: unknown;
  spam?: { spam_count: number; trash_available: boolean };
  onApprove?: (body: unknown) => void;
  onUndo?: () => void;
  onStartSpam?: () => void;
  suggestions?: unknown[];
  items?: (offset: number) => unknown;
  /** What "Organize my mailbox" has on. */
  organize?: { organize_label: boolean; organize_folder: boolean };
}

function makeFetch(opts: MockOpts = {}) {
  const job = opts.job ?? BACKFILLING_JOB;
  const spam = opts.spam ?? { spam_count: 0, trash_available: false };
  let current = opts.existing ?? null;
  return vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const u = String(input);
    const method = init?.method ?? "GET";
    if (u.includes("/auth/me")) return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
    if (u.endsWith("/label-suggestions")) {
      return jsonResponse(200, { suggestions: opts.suggestions ?? [] });
    }
    if (u.includes("/cleanup-spam")) {
      if (method === "POST") {
        opts.onStartSpam?.();
        current = job;
        return jsonResponse(202, { job_id: "spam-1", state: "backfilling" });
      }
      return jsonResponse(200, spam);
    }
    if (u.endsWith("/organize")) {
      return jsonResponse(200, opts.organize ?? { organize_label: true, organize_folder: false });
    }
    if (u.includes("/items?")) {
      const offset = Number(new URL(u, "http://x").searchParams.get("offset"));
      return jsonResponse(200, opts.items?.(offset) ?? { items: [], total: 0 });
    }
    if (u.includes("/approve") && method === "POST") {
      opts.onApprove?.(JSON.parse(String(init?.body)));
      if (opts.approveRefusedBy) {
        current = opts.approveRefusedBy;
        return jsonResponse(409, { detail: { code: "job_not_ready" } });
      }
      return jsonResponse(202, { approved: 1 });
    }
    if (u.includes("/undo") && method === "POST") {
      opts.onUndo?.();
      return jsonResponse(202, { undo_pending: true });
    }
    if (u.endsWith("/cleanup") && method === "GET") return jsonResponse(200, { job: current });
    if (u.endsWith("/cleanup") && method === "POST") {
      if (opts.startRefusedBy) {
        current = opts.startRefusedBy;
        return jsonResponse(409, { detail: { code: "cleanup_active" } });
      }
      current = job;
      return jsonResponse(202, { job_id: "job-1", state: "backfilling" });
    }
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
}

describe("EmailCleanupPass", () => {
  it("says in one line that labels are suggested, and links to them (LUM-1145)", async () => {
    renderView(makeFetch({ existing: READY_JOB, suggestions: [{ key: "health" }, { key: "car" }] }));
    expect(await screen.findByRole("link", { name: "Lumogis suggests 2 new labels" })).toHaveAttribute(
      "href",
      "#labels",
    );
  });

  let originalFetch: typeof fetch;
  beforeEach(() => {
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("starts a cleanup pass and shows progress", async () => {
    renderView(makeFetch());
    fireEvent.click(screen.getByText("Start cleanup"));
    await waitFor(() => expect(screen.getByTestId("cleanup-progress")).toBeInTheDocument());
    expect(screen.getByRole("status")).toHaveTextContent(/Reading and sorting your mail/);
  });

  it("shows proposals for a ready job and approves the selected category", async () => {
    let approved: unknown = null;
    renderView(makeFetch({ job: READY_JOB, onApprove: (b) => (approved = b) }));
    fireEvent.click(screen.getByText("Start cleanup"));
    // Proposal checkboxes render once the (mocked) job resolves to ready.
    const promo = await screen.findByRole("checkbox", { name: "Move to folder: Promotional / bulk" });
    const apply = screen.getByRole("button", { name: "Apply" });
    const remember = screen.getByRole("checkbox", { name: "Do the same with new mail from now on" });
    // Nothing is ticked at the start, and there is nothing to apply or remember.
    for (const box of screen.getAllByRole("checkbox")) expect(box).not.toBeChecked();
    expect(apply).toBeDisabled();
    expect(remember).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(promo);
    fireEvent.click(screen.getByRole("checkbox", { name: "Label: Bills & finance" }));
    fireEvent.click(apply);
    await waitFor(() => expect(approved).not.toBeNull());
    expect(approved).toEqual({
      actions: [
        { category: "promotional_bulk", label: false, move: true },
        { category: "bills_finance", label: true, move: false },
      ],
      remember: false,
    });
  });

  it("groups lines under their category and says what waits for Done", async () => {
    const p = (category: string, label: string, top: string, topLabel: string, can_move = true) => ({
      category, label, top_category: top, top_category_label: topLabel, count: 2, can_label: true, can_move,
    });
    const proposals = [
      p("admin", "Admin", "admin", "Admin"),
      p("school", "School", "admin", "Admin"),
      p("family_personal", "People", "family_personal", "People", false),
    ];
    renderView(makeFetch({ existing: { ...READY_JOB, proposals } }));
    expect(await screen.findByRole("checkbox", { name: "Move to folder: School" })).toBeInTheDocument();
    expect(screen.getByText("Without a label (2)")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Move to folder: People" })).toBeNull();
    expect(screen.getByText("stays in your inbox")).toBeInTheDocument();
    expect(screen.queryByText(/filed when you mark it Done/)).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "Move to folder: School" }));
    expect(screen.getByText("Admin mail is filed when you mark it Done.")).toBeInTheDocument();
  });

  it("remembers the choices for new mail only when ticked", async () => {
    let approved: unknown = null;
    renderView(makeFetch({ existing: READY_JOB, onApprove: (b) => (approved = b) }));
    fireEvent.click(await screen.findByRole("checkbox", { name: "Label: Bills & finance" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Do the same with new mail from now on" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(approved).toMatchObject({ remember: true }));
  });

  it("forgets the new-mail box once nothing is ticked", async () => {
    renderView(makeFetch({ existing: READY_JOB }));
    const label = await screen.findByRole("checkbox", { name: "Label: Bills & finance" });
    const remember = screen.getByRole("checkbox", { name: "Do the same with new mail from now on" });
    fireEvent.click(label);
    fireEvent.click(remember);
    expect(remember).toBeChecked();
    fireEvent.click(label);
    fireEvent.click(label);
    expect(remember).not.toBeChecked();
  });

  it("does not say new mail is sorted once Organize my mailbox is switched off", async () => {
    let asked = false;
    const done = { ...READY_JOB, state: "done", remember: true };
    const off = { organize_label: false, organize_folder: false };
    const inner = makeFetch({ existing: done, organize: off });
    renderView(((input: RequestInfo, init?: RequestInit) => {
      asked = asked || String(input).endsWith("/organize");
      return inner(input, init);
    }) as typeof fetch);
    expect(await screen.findByRole("status")).toHaveTextContent(/Finished/);
    await waitFor(() => expect(asked).toBe(true));
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText(/sorted the same way/)).toBeNull();
  });

  it("offers no label box where labels do not show, and no boxes for Other", async () => {
    const proposals = READY_JOB.proposals.map((p) => ({ ...p, can_label: false }));
    renderView(makeFetch({ existing: { ...READY_JOB, proposals } }), false);
    expect(await screen.findByRole("checkbox", { name: /Move to folder: Bills/ })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: /^Label:/ })).toBeNull();
    expect(screen.queryByRole("checkbox", { name: /Other/ })).toBeNull();
    expect(screen.getByText("Lumogis leaves these where they are.")).toBeInTheDocument();
  });

  it("opens a line to its mails, with why each is there, a page at a time", async () => {
    const mail = (n: number, reason: string, rule: unknown = null) => ({
      signal_id: `s${n}`,
      from_display: n === 1 ? "Shop" : "",
      from_addr: `a${n}@x.example`,
      title: `Mail ${n}`,
      reason,
      rule,
    });
    const rule = { match: { sender_domain: ["x.example"], bulk_header: true } };
    renderView(
      makeFetch({
        existing: READY_JOB,
        items: (offset) =>
          offset === 0
            ? { items: [mail(1, "rule", rule), mail(2, "rule"), mail(3, "pattern"), mail(4, "model")], total: 7 }
            : { items: [mail(5, "earlier"), mail(6, "none"), mail(7, "")], total: 7 },
      }),
    );
    fireEvent.click((await screen.findAllByRole("button", { name: "Show mails" }))[1]!);
    expect(await screen.findByText("Mail 1")).toBeInTheDocument();
    expect(
      screen.getByText("Your rule: from everyone at x.example and it is bulk mail → Bills & finance"),
    ).toBeInTheDocument();
    expect(screen.getByText("One of your rules")).toBeInTheDocument();
    expect(screen.getByText("Recognised by its sender or subject")).toBeInTheDocument();
    expect(screen.getByText("Sorted by the AI")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("Mail 7")).toBeInTheDocument();
    expect(screen.getByText("Kept from before")).toBeInTheDocument();
    expect(screen.getByText("No label fits")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Hide mails" }));
    expect(screen.queryByText("Mail 1")).toBeNull();
  });

  it("says what was labelled, what could not be changed and what stays on", async () => {
    const done = {
      ...READY_JOB,
      state: "done",
      remember: true,
      not_changed: 2,
      counts: { scanned: 4, classified: 4, labeled: 3, executed: 0 },
    };
    const first = renderView(makeFetch({ existing: done }));
    expect(await screen.findByText(/3 labelled, 0 filed/)).toBeInTheDocument();
    expect(screen.getByText(/^Finished ·|^Finished(?!:)/)).toBeInTheDocument();
    expect(screen.getByText("2 mails could not be changed.")).toBeInTheDocument();
    expect(await screen.findByText(/^New mail is sorted the same way/)).toBeInTheDocument();
    first.unmount();

    renderView(makeFetch({ existing: { ...done, reversed: 3, unreversed: 0 } }));
    expect(await screen.findByText(/^New mail is still sorted this way/)).toBeInTheDocument();
    expect(screen.queryByText(/could not be changed/)).toBeNull();
  });

  it("undo posts the reversal", async () => {
    let undone = false;
    renderView(makeFetch({ job: READY_JOB, onUndo: () => (undone = true) }));
    fireEvent.click(screen.getByText("Start cleanup"));
    fireEvent.click(await screen.findByText("Undo this cleanup"));
    await waitFor(() => expect(undone).toBe(true));
  });

  it("offers empty-spam when trash is available and disables it while a job is active", async () => {
    let spammed = false;
    renderView(
      makeFetch({
        job: BACKFILLING_JOB,
        spam: { spam_count: 8, trash_available: true },
        onStartSpam: () => (spammed = true),
      }),
    );
    // Spam status is lazy — check it first (avoids an eager IMAP hit on page load).
    fireEvent.click(screen.getByText("Check spam folder"));
    // Before any window job: the spam button is enabled.
    const spamBtn = await screen.findByText("Empty spam folder → Trash");
    expect(spamBtn).toBeEnabled();
    // Start a window job → it becomes active → spam button disabled (mutual exclusion).
    fireEvent.click(screen.getByText("Start cleanup"));
    await waitFor(() => expect(screen.getByText("Empty spam folder → Trash")).toBeDisabled());
    expect(spammed).toBe(false);
  });

  it("drops the old number of spam mails once emptying has started", async () => {
    renderView(makeFetch({ spam: { spam_count: 3, trash_available: true } }));
    fireEvent.click(screen.getByText("Check spam folder"));
    expect(await screen.findByText(/Spam folder: 3 messages/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Empty spam folder → Trash"));
    expect(await screen.findByText("Check spam folder")).toBeInTheDocument();
    expect(screen.queryByText(/Spam folder: 3 messages/)).toBeNull();
  });

  it("shows a clean-up from an earlier visit, with its groups and undo", async () => {
    renderView(makeFetch({ existing: READY_JOB }));
    expect(await screen.findByRole("checkbox", { name: "Label: Promotional / bulk" })).toBeInTheDocument();
    expect(screen.getByText(/Waiting for your choice/)).toBeInTheDocument();
    expect(screen.getByText("Undo this cleanup")).toBeEnabled();
    expect(screen.getByText("Start cleanup")).toBeDisabled();
  });

  it("offers undo for a finished clean-up only while something can be taken back", async () => {
    const done = { ...READY_JOB, state: "done", counts: { scanned: 40, classified: 40, labeled: 0, executed: 5 } };
    const first = renderView(makeFetch({ existing: { ...done, unreversed: 5 } }));
    expect(await screen.findByText("Undo this cleanup")).toBeEnabled();
    expect(screen.getByText("Start cleanup")).toBeEnabled();
    first.unmount();

    renderView(makeFetch({ existing: { ...done, undoable: false, reversed: 5, unreversed: 0 } }));
    expect(await screen.findByText(/Undone: 5 changes taken back/)).toBeInTheDocument();
    expect(screen.queryByText("Undo this cleanup")).toBeNull();
  });

  it("says how much of an undo could not be put back", async () => {
    renderView(makeFetch({ existing: { ...READY_JOB, state: "failed", reversed: 1, unreversed: 2 } }));
    expect(
      await screen.findByText(/Partly undone: 1 change taken back, 2 could not be put back/),
    ).toBeInTheDocument();
  });

  it("shows the open clean-up when a start is refused", async () => {
    renderView(makeFetch({ startRefusedBy: READY_JOB }));
    fireEvent.click(screen.getByText("Start cleanup"));
    expect(await screen.findByText(/already open for this mailbox/)).toBeInTheDocument();
    expect(await screen.findByRole("checkbox", { name: "Label: Bills & finance" })).toBeInTheDocument();
  });

  it("drops the ticks when the mailbox's clean-up is another one", async () => {
    const newer = { ...READY_JOB, job_id: "job-2" };
    renderView(makeFetch({ existing: READY_JOB, approveRefusedBy: newer }));
    const move = "Move to folder: Promotional / bulk";
    fireEvent.click(await screen.findByRole("checkbox", { name: move }));
    expect(screen.getByRole("checkbox", { name: move })).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(screen.getByRole("checkbox", { name: move })).not.toBeChecked());
  });

  it("can be closed without changes, also when nothing was found", async () => {
    let approved: unknown = null;
    renderView(makeFetch({ existing: { ...READY_JOB, proposals: [] }, onApprove: (b) => (approved = b) }));
    fireEvent.click(await screen.findByText("Close without changes"));
    await waitFor(() => expect(approved).toEqual({ actions: [], remember: false }));
  });
});
