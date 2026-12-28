// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1147 — Move on a card and in the bulk bar, only for the viewer's own mail.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

const mocks = vi.hoisted(() => ({
  listSources: vi.fn(),
  listSignals: vi.fn(),
  getTaxonomy: vi.fn(),
  moveMail: vi.fn(),
  moveInParts: vi.fn(),
  getMailLike: vi.fn(),
}));
vi.mock("../../../src/api/meEmailLabels", () => ({ getTaxonomy: mocks.getTaxonomy }));
vi.mock("../../../src/api/emailMoves", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  moveInParts: mocks.moveInParts,
  getMailLike: mocks.getMailLike,
}));
vi.mock("../../../src/api/emailSources", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  listSources: mocks.listSources,
  listSignals: mocks.listSignals,
}));
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client: {} }) }));

import { EmailInboxView } from "../../../src/features/email/EmailInboxView";
import { MoveMenu } from "../../../src/features/email/MoveMenu";

const cat = (slug: string, label: string, parent = "", enabled = true) => ({
  slug, label, parent, enabled, is_custom: false, is_protected: false, sort: 0, hint: "",
});
const TAXONOMY = [
  cat("family_personal", "People"),
  cat("admin", "Admin"),
  cat("updates", "Updates"),
  cat("school", "School", "admin"),
  cat("clubs", "Clubs", "admin", false),
  cat("other", "Other", "family_personal"),
];

const source = {
  id: "src-A", name: "Mailbox", source_type: "imap", url: "imap://h/a", category: "email",
  active: true, poll_interval: 900, last_polled_at: null, last_signal_at: null, polling_active: true,
};
const sig = (id: string, extra: Record<string, unknown> = {}) => ({
  signal_id: id, source_id: "src-A", title: `Title ${id}`, url: `imap://src-A/1/${id}`,
  category: "updates", category_label: "Updates", scope: "personal", published_at: null,
  content_summary: "", importance_score: 0.9, ...extra,
});

function renderInbox(signals: unknown[]) {
  mocks.listSources.mockResolvedValue({ sources: [source], total: 1 });
  mocks.listSignals.mockResolvedValue({ signals, total: signals.length });
  mocks.getTaxonomy.mockResolvedValue({ categories: TAXONOMY });
  mocks.moveInParts.mockResolvedValue({ steps: [7], moved: 1, skipped: [], failed: [] });
  mocks.getMailLike.mockResolvedValue({
    sender: "", domain: null, future: false, folder: null, mails: [], more: false, checked: true,
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <EmailInboxView />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.clearAllMocks();
  onlineManager.setOnline(true);
});

async function moveFromCard(id: string) {
  const card = await screen.findByTestId(`email-card-${id}`);
  await userEvent.click(within(card).getByRole("button", { name: "Move" }));
  await userEvent.click(await screen.findByRole("menuitemradio", { name: "Admin" }));
  return card;
}

describe("MoveMenu", () => {
  it("lists the categories with their labels, the current place ticked and disabled", async () => {
    const onMove = vi.fn();
    render(<MoveMenu taxonomy={TAXONOMY} current="school" onMove={onMove} />);
    await userEvent.click(screen.getByRole("button", { name: "Move" }));
    const items = await screen.findAllByRole("menuitemradio");
    expect(items.map((i) => i.textContent)).toEqual(["People", "Admin", "School", "Updates"]);
    expect(items[2]).toHaveAttribute("aria-checked", "true");
    expect(items[2]).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(items[1]);
    expect(onMove).toHaveBeenCalledWith("admin");
  });
});

describe("Move in the inbox", () => {
  it("moves a mail from its card, and offers nothing to another member's mail", async () => {
    renderInbox([sig("mine"), sig("theirs", { source_id: "src-B", scope: "shared" })]);
    const mine = await screen.findByTestId("email-card-mine");
    expect(
      within(screen.getByTestId("email-card-theirs")).queryByRole("button", { name: "Move" }),
    ).toBeNull();

    await userEvent.click(within(mine).getByRole("button", { name: "Move" }));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "Admin" }));

    expect(mocks.moveInParts).toHaveBeenCalledWith(expect.anything(), ["mine"], "admin");
    expect(await screen.findByText("Moved to Admin.")).toBeInTheDocument();
  });

  it("offers Move on a done card", async () => {
    renderInbox([sig("d1", { triage_status: "done" })]);
    const card = await screen.findByTestId("email-card-d1");
    expect(within(card).getByRole("button", { name: "Move" })).toBeInTheDocument();
  });

  it("moves the viewer's own mail of a selection and says what couldn't be moved", async () => {
    renderInbox([sig("a"), sig("b", { source_id: "src-B", scope: "shared" })]);
    await screen.findByTestId("email-card-a");
    await userEvent.click(screen.getByTestId("select-all-needs_you"));
    await userEvent.click(screen.getByRole("button", { name: "Move to…" }));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "School" }));

    expect(mocks.moveInParts).toHaveBeenCalledWith(expect.anything(), ["a"], "school");
    expect(
      await screen.findByText("Moved to School. 1 mail couldn't be moved."),
    ).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId("bulk-action-bar")).toBeNull());
  });

  it("has no Move to… when none of the selection is the viewer's own", async () => {
    renderInbox([sig("b", { source_id: "src-B", scope: "shared" })]);
    await screen.findByTestId("email-card-b");
    await userEvent.click(screen.getByTestId("select-all-needs_you"));
    expect(screen.getByTestId("bulk-action-bar")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Move to…" })).toBeNull();
  });

  it("puts the focus on the offer after a move from a card", async () => {
    renderInbox([sig("a")]);
    await moveFromCard("a");
    const offer = await screen.findByTestId("move-offer");
    await waitFor(() => expect(offer).toHaveFocus());
  });

  it("takes only the moved mail out of the selection", async () => {
    renderInbox([sig("a"), sig("b")]);
    await screen.findByTestId("email-card-a");
    await userEvent.click(screen.getByTestId("select-all-needs_you"));
    await moveFromCard("a");
    await screen.findByTestId("move-offer");
    expect(screen.getByTestId("bulk-action-bar")).toHaveTextContent("1 selected");
  });

  it("says when a move from a card failed, and puts the focus there", async () => {
    renderInbox([sig("a")]);
    mocks.moveInParts.mockRejectedValue(new Error("down"));
    const card = await moveFromCard("a");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn't move. Try again.");
    await waitFor(() => expect(alert.parentElement).toHaveFocus());
    expect(within(card).getByRole("button", { name: "Move" })).toBeEnabled();
  });

  it("tries a move also when the browser says it is offline", async () => {
    renderInbox([sig("a")]);
    await screen.findByTestId("email-card-a");
    onlineManager.setOnline(false);
    mocks.moveInParts.mockRejectedValue(new TypeError("Failed to fetch"));
    await moveFromCard("a");
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't move. Try again.");
  });
});
