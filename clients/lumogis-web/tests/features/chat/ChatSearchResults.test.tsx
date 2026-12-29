// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatSearchResults } from "../../../src/features/chat/ChatSearchResults";
import { hit, json, searchSetup } from "./chatSearchHarness";

const online = vi.hoisted(() => ({ value: true }));
vi.mock("../../../src/pwa/useOnlineStatus", () => ({ useOnlineStatus: () => online.value }));

function show(ctx: ReturnType<typeof searchSetup>, term = "roofer", props: Record<string, unknown> = {}) {
  const onOpen = vi.fn();
  render(<ChatSearchResults client={ctx.client} term={term} pageSize={20} onOpen={onOpen} {...props} />, {
    wrapper: ctx.wrap,
  });
  return onOpen;
}

beforeEach(() => {
  online.value = true;
});
afterEach(() => vi.useRealTimers());

describe("ChatSearchResults (LUM-1049)", () => {
  it("W5 an own message hit shows the title and the marked snippet; it opens on click", async () => {
    const ctx = searchSetup(() => ({ results: [hit()], next_cursor: null }));
    const onOpen = show(ctx);
    const row = await screen.findByRole("button", { name: /Roof quote/ });
    expect(row.querySelector("mark")?.textContent).toBe("roofer");
    expect(row.querySelector('[data-kind="own"]')).not.toBeNull();
    await userEvent.setup().click(row);
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ conversation_id: hit().conversation_id }));
  });

  it("W5 title hit marks the title; household hit says who shared it; other version and Shared are labelled", async () => {
    const ctx = searchSetup(() => ({
      results: [
        hit({ conversation_id: "a", title: "Roofer plan", match: { field: "title", message_id: null, snippet: "Roofer plan", highlights: [{ start: 0, end: 6 }] } }),
        hit({ conversation_id: "b", title: "Holiday", is_owner: false, shared_by: "Anna", scope: "shared", share_status: "shared", match: { field: "summary", message_id: null, snippet: "holiday plans", highlights: [] } }),
        hit({ conversation_id: "c", title: "Gutter", share_status: "shared", match: { in_other_version: true } }),
      ],
    }));
    show(ctx);
    const rows = await screen.findAllByRole("button");
    expect(rows[0]!.querySelector("mark")?.textContent).toBe("Roofer");
    expect(rows[1]!.textContent).toContain("Shared by Anna · holiday plans");
    expect(rows[1]!.querySelector('[data-kind="household"]')).not.toBeNull();
    expect(rows[2]!.textContent).toContain("In another version");
    expect(rows[2]!.textContent).toContain("· Shared");
  });

  it("an archived chat of your own says so", async () => {
    const ctx = searchSetup(() => ({
      results: [hit({ conversation_id: "a", title: "Old roof", archived: true }), hit({ conversation_id: "b" })],
    }));
    show(ctx);
    const rows = await screen.findAllByRole("button");
    expect(rows[0]!.textContent).toContain("Old roof · Archived");
    expect(rows[1]!.textContent).not.toContain("Archived");
  });

  it("W6 loading, empty, failure with Try again, Show more", async () => {
    let call = 0;
    const ctx = searchSetup((url) => {
      call += 1;
      if (call === 1) return json(503, { detail: { error: "search_unavailable" } });
      if (url.searchParams.get("cursor")) return { results: [hit({ conversation_id: "p2", title: "Second" })] };
      return { results: [hit({ conversation_id: "p1", title: "First" })], next_cursor: "cur" };
    });
    show(ctx);
    expect(screen.queryByText("No chats match.")).toBeNull(); // not while fetching
    expect(await screen.findByRole("alert")).toHaveTextContent("Chats couldn't be searched right now.");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("First")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("Second")).toBeInTheDocument();
    expect(screen.getByText("First")).toBeInTheDocument();
  });

  it("W6 empty says No chats match", async () => {
    show(searchSetup(() => ({ results: [] })));
    expect(await screen.findByText("No chats match.")).toBeInTheDocument();
  });

  it("W6 offline: says so and sends no request", async () => {
    online.value = false;
    const ctx = searchSetup(() => ({ results: [hit()] }));
    show(ctx);
    expect(screen.getByText("Chats can be searched when you're online.")).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 30));
    expect(ctx.urls).toHaveLength(0);
  });

  it("W6 busy: two quiet retries a second apart keep the rows, never the alert; a third busy shows it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let call = 0;
    const ctx = searchSetup(() => {
      call += 1;
      return call <= 1 ? json(503, { detail: { error: "search_busy" } }) : { results: [hit({ title: "Found it" })] };
    });
    show(ctx);
    await waitFor(() => expect(ctx.urls).toHaveLength(1));
    expect(screen.queryByRole("alert")).toBeNull();
    await act(async () => void vi.advanceTimersByTime(1100));
    expect(await screen.findByText("Found it")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("W6 busy three times in a row shows the failed line", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const ctx = searchSetup(() => json(503, { detail: { error: "search_busy" } }));
    show(ctx);
    for (let i = 0; i < 3; i += 1) await act(async () => void (await vi.advanceTimersByTimeAsync(1100)));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(ctx.urls).toHaveLength(3);
  });

  it("W6 an unavailable search is not retried", async () => {
    const ctx = searchSetup(() => json(503, { detail: { error: "search_unavailable" } }));
    show(ctx);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(ctx.urls).toHaveLength(1);
  });

  it("W8b words without a 3-character run say where to type more; a mixed query does not", async () => {
    for (const [term, shown] of [["ab", true], ["c++", true], ["50%", true], ["ab roofer", false]] as const) {
      const ctx = searchSetup(() => ({ results: [] }));
      const view = render(<ChatSearchResults client={ctx.client} term={term} pageSize={20} onOpen={vi.fn()} />, { wrapper: ctx.wrap });
      await screen.findByText("No chats match.");
      const hint = "Type a word of 3 or more letters or digits to search inside chats.";
      expect(screen.queryByText(hint) !== null, term).toBe(shown);
      view.unmount();
    }
  });
});
