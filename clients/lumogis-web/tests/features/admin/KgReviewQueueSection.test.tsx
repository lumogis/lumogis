// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-960 — Settings → Knowledge graph → "Needs a decision". What the queue holds and
// how decisions are accepted is computed by the server (test_review_queue.py); these
// tests prove the calls the page makes, the words it uses, and that no server text leaks.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { ReviewQueueItem } from "../../../src/api/kgAdmin";
import { AccessTokenStore } from "../../../src/api/tokens";
import { KgReviewQueueSection } from "../../../src/features/admin/KgReviewQueueSection";
import { jsonResponse } from "../../helpers/jsonResponse";

let client: ApiClient;
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client }) }));
const notifyDone = vi.fn();
vi.mock("../../../src/copy/feedback", async (orig) => ({
  ...(await orig<typeof import("../../../src/copy/feedback")>()),
  notifyDone: (m: string) => notifyDone(m),
}));

const AMBIGUOUS: ReviewQueueItem = {
  item_type: "ambiguous_entity",
  item_id: "a1",
  priority: 1,
  user_id: "u1",
  candidate_a: { entity_id: "e1", name: "Ann Lee", entity_type: "Person" },
  candidate_b: { entity_id: "e2", name: "A. Lee", entity_type: "Person" },
  reason: "SERVER-REASON",
};
const VIOLATION: ReviewQueueItem = {
  item_type: "constraint_violation",
  item_id: "v1",
  priority: 0.9,
  user_id: "default",
  violation: { rule_name: "no_self_loop", severity: "CRITICAL", detail: "SERVER-DETAIL entity loop" },
};
const STAGED: ReviewQueueItem = {
  item_type: "staged_entity",
  item_id: "s1",
  priority: 0.7,
  user_id: "u1",
  entity: { entity_id: "e3", name: "Acme", entity_type: "Organisation", mention_count: 1, extraction_quality: 0.5 },
};
const ORPHAN: ReviewQueueItem = {
  item_type: "orphan_entity",
  item_id: "o1",
  priority: 0.5,
  user_id: "gone",
  entity: { entity_id: "e4", name: "Lonely", entity_type: "Person", mention_count: 3 },
};
const USERS = [{ id: "u1", email: "ann@home.lan", role: "user", disabled: false }];

interface Opts {
  items?: ReviewQueueItem[];
  users?: unknown[];
  decide?: () => Response;
  queueStatus?: number;
}

function mount(opts: Opts = {}) {
  let items = opts.items ?? [AMBIGUOUS, VIOLATION, STAGED, ORPHAN];
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.includes("/review-queue/decide")) {
      const res = opts.decide ? opts.decide() : jsonResponse(200, { status: "ok" });
      if (res.ok) items = [];
      return res;
    }
    if (u.includes("/review-queue")) {
      if (opts.queueStatus) return jsonResponse(opts.queueStatus, { detail: "nope" });
      return jsonResponse(200, { items, next_cursor: null });
    }
    if (u.includes("/api/v1/admin/users")) return jsonResponse(200, opts.users ?? USERS);
    void init;
    return jsonResponse(404, {});
  });
  client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as unknown as typeof fetch });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <KgReviewQueueSection />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const calls = (needle: string) => fetchImpl.mock.calls.filter(([u]) => String(u).includes(needle));
  const decideBody = (n = 0) => JSON.parse(String((calls("/review-queue/decide")[n]![1] as RequestInit).body));
  return { fetchImpl, calls, decideBody };
}

function row(text: string | RegExp): HTMLElement {
  return screen.getByText(text).closest("li") as HTMLElement;
}

describe("KgReviewQueueSection (LUM-960)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("renders one item of each kind with its sentence, owner and buttons", async () => {
    mount();
    expect(await screen.findByText("Are these the same?")).toBeInTheDocument();
    expect(screen.getByText("Ann Lee (person) and A. Lee (person)")).toBeInTheDocument();
    expect(screen.getByText("An entry lists itself as its own source.")).toBeInTheDocument();
    expect(screen.getByText("Lumogis isn't sure about Acme (organisation), mentioned once.")).toBeInTheDocument();
    expect(screen.getByText("Lonely isn't linked to anything.")).toBeInTheDocument();
    // Owner: a listed member by email, "default" by its history, an unknown id as "a member".
    await waitFor(() => expect(screen.getAllByText("ann@home.lan")).toHaveLength(2));
    expect(screen.getByText("From before sign-in was on")).toBeInTheDocument();
    expect(screen.getByText("From a member")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Same, merge them" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Different" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Keep" })).toBeInTheDocument();
  });

  it("shows no server text (description, reason, rule detail)", async () => {
    mount();
    await screen.findByText("Are these the same?");
    expect(screen.queryByText(/SERVER-/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/SERVER-/);
  });

  it.each([
    ["Same, merge them", "ambiguous_entity", "a1", "merge"],
    ["Different", "ambiguous_entity", "a1", "distinct"],
    ["Keep", "staged_entity", "s1", "promote"],
  ])("%s posts %s %s %s with no user_id", async (button, type, id, action) => {
    const { calls, decideBody } = mount();
    await userEvent.click(await screen.findByRole("button", { name: button }));
    await waitFor(() => expect(calls("/review-queue/decide")).toHaveLength(1));
    expect(decideBody()).toEqual({ item_type: type, item_id: id, action });
  });

  it("Dismiss posts suppress for a violation and dismiss for an orphan", async () => {
    const { calls, decideBody } = mount();
    await screen.findByText("Are these the same?");
    await userEvent.click(within(row("An entry lists itself as its own source.")).getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(calls("/review-queue/decide")).toHaveLength(1));
    expect(decideBody(0).action).toBe("suppress");
  });

  it("Dismiss on an orphan posts dismiss", async () => {
    const { calls, decideBody } = mount({ items: [ORPHAN] });
    await userEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(calls("/review-queue/decide")).toHaveLength(1));
    expect(decideBody()).toEqual({ item_type: "orphan_entity", item_id: "o1", action: "dismiss" });
  });

  it("Discard asks first: Cancel posts nothing, Confirm posts discard", async () => {
    const { calls, decideBody } = mount({ items: [STAGED] });
    await userEvent.click(await screen.findByRole("button", { name: "Discard" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText(/It can come back if a new document mentions it\./)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(calls("/review-queue/decide")).toHaveLength(0);

    await userEvent.click(screen.getByRole("button", { name: "Discard" }));
    const again = await screen.findByRole("alertdialog");
    await userEvent.click(within(again).getByRole("button", { name: "Discard" }));
    await waitFor(() => expect(calls("/review-queue/decide")).toHaveLength(1));
    expect(decideBody().action).toBe("discard");
  });

  it("after a decision the queue is fetched again and a toast fires", async () => {
    const { calls } = mount({ items: [STAGED] });
    await userEvent.click(await screen.findByRole("button", { name: "Keep" }));
    expect(await screen.findByText("Nothing needs a decision.")).toBeInTheDocument();
    expect(calls("/review-queue?source=all").length).toBeGreaterThanOrEqual(2);
    expect(notifyDone).toHaveBeenCalledWith("Done.");
  });

  it("409 sharing_differs shows the Web sentence, not the server's", async () => {
    mount({
      items: [AMBIGUOUS],
      decide: () => jsonResponse(409, { detail: { code: "sharing_differs", message: "server text" } }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Same, merge them" }));
    expect(
      await screen.findByText("One of these entries is shared with the household. Merge them from the entry page."),
    ).toBeInTheDocument();
    expect(screen.queryByText("server text")).toBeNull();
  });

  it("404 says someone decided it already and fetches the queue again", async () => {
    const { calls } = mount({ items: [ORPHAN], decide: () => jsonResponse(404, { detail: "not found" }) });
    await userEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
    expect(await screen.findByText("Someone already decided this one.")).toBeInTheDocument();
    await waitFor(() => expect(calls("/review-queue?source=all").length).toBeGreaterThanOrEqual(2));
  });

  it("an empty queue says so and makes no members request", async () => {
    const { calls } = mount({ items: [] });
    expect(await screen.findByText("Nothing needs a decision.")).toBeInTheDocument();
    expect(calls("/api/v1/admin/users")).toHaveLength(0);
  });

  it("20 items add the 'first 20' line; 19 do not", async () => {
    const many = (n: number): ReviewQueueItem[] =>
      Array.from({ length: n }, (_, i) => ({ ...ORPHAN, item_id: `o${i}`, entity: { ...ORPHAN.entity, name: `N${i}` } }) as ReviewQueueItem);
    mount({ items: many(20) });
    expect(await screen.findByText("Showing the first 20. More appear as you decide these.")).toBeInTheDocument();
  });

  it("19 items show no 'first 20' line", async () => {
    const items = Array.from({ length: 19 }, (_, i) => ({ ...ORPHAN, item_id: `o${i}` }) as ReviewQueueItem);
    mount({ items });
    await screen.findAllByRole("button", { name: "Dismiss" });
    expect(screen.queryByText(/Showing the first/)).toBeNull();
  });

  it("a default item has no owner line when the members list is empty", async () => {
    mount({ items: [VIOLATION], users: [] });
    await screen.findByText("An entry lists itself as its own source.");
    await waitFor(() => expect(screen.queryByText("From before sign-in was on")).toBeNull());
  });

  it("an unknown rule reads as the generic sentence", async () => {
    const odd: ReviewQueueItem = { ...VIOLATION, violation: { rule_name: "something_new", detail: "SERVER-DETAIL" } };
    mount({ items: [odd] });
    expect(await screen.findByText("Something about an entry looks wrong.")).toBeInTheDocument();
  });

  it("a staged entry mentioned 3 times reads '3 times'", async () => {
    const three: ReviewQueueItem = { ...STAGED, entity: { ...STAGED.entity, mention_count: 3 } } as ReviewQueueItem;
    mount({ items: [three] });
    expect(await screen.findByText(/mentioned 3 times\./)).toBeInTheDocument();
  });

  it("a load error shows the retry state, not server text", async () => {
    mount({ queueStatus: 500 });
    expect(await screen.findByText("Lumogis couldn't load the entries waiting for a decision.")).toBeInTheDocument();
    expect(screen.queryByText("nope")).toBeNull();
  });
});
