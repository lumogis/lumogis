// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1147 — Recently sorted: every kind and state, Undo, and the two questions.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

const mocks = vi.hoisted(() => ({
  getRecentlySorted: vi.fn(),
  undoStep: vi.fn(),
  makeMoveRule: vi.fn(),
  dismissStep: vi.fn(),
  undoCleanup: vi.fn(),
}));
vi.mock("../../../src/api/emailMoves", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  getRecentlySorted: mocks.getRecentlySorted,
  undoStep: mocks.undoStep,
  makeMoveRule: mocks.makeMoveRule,
  dismissStep: mocks.dismissStep,
}));
vi.mock("../../../src/api/emailSources", () => ({ undoCleanup: mocks.undoCleanup }));
vi.mock("../../../src/api/emailAttachmentIngest", () => ({
  fetchCandidates: vi.fn().mockResolvedValue({ pending_total: 0 }),
}));
vi.mock("../../../src/api/meEmailLabels", () => ({
  getTaxonomy: vi.fn().mockResolvedValue({
    categories: [
      { slug: "admin", label: "Admin", parent: "", enabled: true },
      { slug: "promotional_bulk", label: "Offers", parent: "", enabled: true },
    ],
  }),
  switchRule: vi.fn(),
}));
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client: {} }) }));

import { ApiError } from "../../../src/api/client";
import type { RecentEntry } from "../../../src/api/emailMoves";
import { RecentlySortedPage } from "../../../src/features/email/RecentlySortedPage";

const year = new Date().getFullYear();

const entry = (over: Partial<RecentEntry>): RecentEntry => ({
  id: 1,
  kind: "moved",
  source_id: "src-A",
  state: "done",
  created_at: "2026-12-20T09:00:00Z",
  mails: 1,
  to: "admin",
  sender: "office@school.example",
  ask: false,
  left: 0,
  waiting: 0,
  rule: null,
  titles: [],
  job_id: null,
  window: null,
  ...over,
});

function renderPage(steps: RecentEntry[]) {
  mocks.getRecentlySorted.mockResolvedValue({ steps });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData(["email-labels", "rules"], []);
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <RecentlySortedPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

const APP_LINE = "You moved a mail from office@school.example to Admin in your mail app.";
const RULE = {
  rule_id: "moved_1",
  priority: -20,
  match: { sender: ["office@school.example"] },
  category: "admin",
  enabled: true,
};

const line = async (text: string) => (await screen.findByText(text)).closest("li") as HTMLElement;

beforeEach(() => {
  vi.clearAllMocks();
  mocks.undoStep.mockResolvedValue({ undone: 1, kept: 0, rules: [] });
  mocks.undoCleanup.mockResolvedValue({ undo_pending: true });
  mocks.makeMoveRule.mockResolvedValue({ rule_id: "moved_1" });
  mocks.dismissStep.mockResolvedValue(undefined);
});

describe("RecentlySortedPage", () => {
  it("says what each kind of step did", async () => {
    renderPage([
      entry({ id: 1 }),
      entry({ id: 2, kind: "older", mails: 13 }),
      entry({ id: 3, kind: "auto", mails: 8, to: "promotional_bulk", sender: "" }),
      entry({ id: 4, kind: "app" }),
      entry({
        id: null,
        kind: "cleanup",
        job_id: "job-1",
        mails: 312,
        to: null,
        sender: "",
        window: { start: `${year}-12-01`, end: `${year}-12-20` },
      }),
    ]);
    for (const text of [
      "You moved a mail from office@school.example to Admin",
      "13 older mails from office@school.example to Admin · you approved this",
      "8 mails to Offers · without asking",
      "You moved a mail from office@school.example to Admin in your mail app.",
      "Clean-up of 1 to 20 December: 312 mails · you approved this",
    ]) {
      expect(await screen.findByText(text)).toBeInTheDocument();
    }
    const app = await line("You moved a mail from office@school.example to Admin in your mail app.");
    expect(within(app).queryByRole("button", { name: /Undo/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Recently sorted" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("says where each step stands", async () => {
    renderPage([
      entry({ id: 1, state: "open" }),
      entry({ id: 2, kind: "auto", left: 2, mails: 3, sender: "" }),
      entry({ id: 3, state: "open", waiting: 1, to: "promotional_bulk" }),
      entry({ id: 4, state: "undone", sender: "a@b.example" }),
      entry({ id: 5, state: "undoing", sender: "c@d.example" }),
    ]);
    expect(
      within(await line("You moved a mail from office@school.example to Admin")).getByText(
        "Your mailbox follows at the next check",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText("2 could not be changed completely"),
    ).toBeInTheDocument();
    const waits = await line("You moved a mail from office@school.example to Offers");
    expect(waits).toHaveTextContent("1 mail waits for your answer about a folder.");
    expect(within(waits).getByRole("link")).toHaveAttribute("href", "/settings/email");
    const undone = await line("You moved a mail from a@b.example to Admin");
    expect(within(undone).getByText("Undone")).toBeInTheDocument();
    expect(within(undone).queryByRole("button", { name: /Undo/ })).toBeNull();
    expect(screen.getByText("Being undone")).toBeInTheDocument();
  });

  it("shows the titles", async () => {
    renderPage([entry({ mails: 22, titles: ["Sports day"] })]);
    await userEvent.click(await screen.findByRole("button", { name: /^Show mails/ }));
    expect(screen.getByText("Sports day")).toBeInTheDocument();
    expect(screen.getByText("and 21 more")).toBeInTheDocument();
  });

  it("undoes a step and asks about the rule behind it", async () => {
    mocks.undoStep.mockResolvedValue({
      undone: 8,
      kept: 0,
      rules: [
        { rule_id: "moved_1", priority: -20, match: { sender: ["a@b.example"] }, category: "admin", enabled: true },
      ],
    });
    renderPage([entry({ id: 9, kind: "auto", mails: 8, sender: "" })]);
    await userEvent.click(await screen.findByRole("button", { name: /^Undo/ }));
    expect(mocks.undoStep).toHaveBeenCalledWith(expect.anything(), 9);
    expect(
      await screen.findByText("You also have this rule: from a@b.example, goes to Admin. Switch it off?"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Keep it" })).toBeInTheDocument();
  });

  it("asks before undoing a clean-up, and uses its own undo", async () => {
    renderPage([entry({ id: null, kind: "cleanup", job_id: "job-1", mails: 3, sender: "" })]);
    await userEvent.click(await screen.findByRole("button", { name: /^Undo/ }));
    const dialog = await screen.findByRole("alertdialog");
    expect(mocks.undoCleanup).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(mocks.undoCleanup).toHaveBeenCalledWith(expect.anything(), "src-A", "job-1"),
    );
    expect(mocks.undoStep).not.toHaveBeenCalled();
  });

  it("answers the question about a move in the mail app", async () => {
    renderPage([
      entry({ id: 4, kind: "app", ask: true }),
      entry({ id: 5, kind: "app", ask: true, sender: "c@d.example" }),
    ]);
    const first = await line("You moved a mail from office@school.example to Admin in your mail app.");
    await userEvent.click(within(first).getByRole("button", { name: "Always" }));
    expect(mocks.makeMoveRule).toHaveBeenCalledWith(expect.anything(), 4, "sender");
    const second = await line("You moved a mail from c@d.example to Admin in your mail app.");
    await userEvent.click(within(second).getByRole("button", { name: "No" }));
    expect(mocks.dismissStep).toHaveBeenCalledWith(expect.anything(), 5);
  });

  it("says when there is nothing", async () => {
    renderPage([]);
    expect(await screen.findByText("Nothing sorted in the last 30 days.")).toBeInTheDocument();
  });

  it("says how many mails an undone step could not put back", async () => {
    renderPage([entry({ state: "undone", mails: 3, left: 2 })]);
    expect(
      await screen.findByText("Undone, but 2 mails could not be put back."),
    ).toBeInTheDocument();
  });

  it("says what Always does from then on", async () => {
    const before = entry({ kind: "app", ask: true });
    const qc = renderPage([before]);
    const row = await line(APP_LINE);
    mocks.getRecentlySorted.mockResolvedValue({ steps: [{ ...before, ask: false, rule: RULE }] });
    await userEvent.click(within(row).getByRole("button", { name: "Always" }));
    expect(
      await screen.findByText("Future mail from office@school.example goes to Admin."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Always" })).toBeNull();
    expect(qc.getQueryState(["email-labels", "rules"])?.isInvalidated).toBe(true);
  });

  it("drops the question after No", async () => {
    const before = entry({ kind: "app", ask: true });
    renderPage([before]);
    const row = await line(APP_LINE);
    mocks.getRecentlySorted.mockResolvedValue({ steps: [{ ...before, ask: false }] });
    await userEvent.click(within(row).getByRole("button", { name: "No" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Always" })).toBeNull());
    expect(screen.queryByText(/Future mail/)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows no error for a step that was undone elsewhere", async () => {
    mocks.undoStep.mockRejectedValue(new ApiError(409, "x", "already_undone"));
    renderPage([entry({})]);
    const button = await screen.findByRole("button", { name: /^Undo/ });
    mocks.getRecentlySorted.mockResolvedValue({ steps: [entry({ state: "undone" })] });
    await userEvent.click(button);
    expect(await screen.findByText("Undone")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says when nothing was undone, also once the server calls the step undone", async () => {
    mocks.undoStep.mockResolvedValue({ undone: 0, kept: 0, rules: [] });
    renderPage([entry({})]);
    const button = await screen.findByRole("button", { name: /^Undo/ });
    mocks.getRecentlySorted.mockResolvedValue({ steps: [entry({ state: "undone" })] });
    await userEvent.click(button);
    expect(
      await screen.findByText("Nothing was undone. There was nothing left to put back."),
    ).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Undo/ })).toBeNull());
    expect(screen.queryByText("Undone")).toBeNull();
  });

  it("says before the Undo of an automatic step what it does", async () => {
    renderPage([entry({ kind: "auto", mails: 8, sender: "" })]);
    expect(
      await screen.findByText(
        "Undo puts the mails back in your inbox. They keep their category.",
      ),
    ).toBeInTheDocument();
  });

  it("says why a clean-up can't be undone now", async () => {
    mocks.undoCleanup.mockRejectedValue(new ApiError(409, "x", "cleanup_active"));
    renderPage([entry({ id: null, kind: "cleanup", job_id: "job-1", sender: "" })]);
    await userEvent.click(await screen.findByRole("button", { name: /^Undo/ }));
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Undo" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A clean-up is already open for this mailbox.",
    );
  });

  it.each(["open", "undoing"] as const)(
    "asks again while a step is %s, and stops after a while",
    async (state) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        renderPage([entry({ state })]);
        await screen.findByText("You moved a mail from office@school.example to Admin");
        await vi.advanceTimersByTimeAsync(12_000);
        expect(mocks.getRecentlySorted.mock.calls.length).toBeGreaterThanOrEqual(3);
        await vi.advanceTimersByTimeAsync(4 * 60_000);
        const calls = mocks.getRecentlySorted.mock.calls.length;
        await vi.advanceTimersByTimeAsync(60_000);
        expect(mocks.getRecentlySorted).toHaveBeenCalledTimes(calls);
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it("asks only once when nothing is open", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderPage([entry({})]);
      await screen.findByText("You moved a mail from office@school.example to Admin");
      await vi.advanceTimersByTimeAsync(30_000);
      expect(mocks.getRecentlySorted).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });
});
