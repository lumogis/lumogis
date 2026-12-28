// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1038 — the once-a-week line on the first chat screen: show, close, follow, an idle
// week, an error, and no request at all once the week is hidden.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { OnlineActivityResponse } from "../../../src/api/onlineActivity";

const state = { fetchImpl: vi.fn(), user: { id: "u1", role: "user" } as { id: string; role: string } | null };
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({
    client: {
      getJson: (path: string) =>
        path.startsWith("/api/v1/models")
          ? Promise.resolve({ models: [{ id: "claude", label: "Claude", is_local: false }] })
          : state.fetchImpl(path),
    },
  }),
  useUser: () => state.user,
}));

import { WeeklyOnlineLine } from "../../../src/features/chat/WeeklyOnlineLine";

const KEY = "lumogis:online-week-seen";

function resp(over: Partial<OnlineActivityResponse> = {}): OnlineActivityResponse {
  return {
    week: 1,
    week_start: "2026-12-06T23:00:00Z",
    week_end: "2026-12-13T23:00:00Z",
    timezone: "Europe/Berlin",
    timezone_source: "saved",
    online_questions: 2,
    local_questions: 3,
    by_model: [{ model: "claude", questions: 2 }],
    kinds: [],
    chats: [],
    more_chats: 0,
    other_online: 0,
    recorded_since: null,
    lookup_models: [],
    connected_app_last_used_at: null,
    background_online: [],
    checks_failed: [],
    ...over,
  };
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <WeeklyOnlineLine />
      </MemoryRouter>
    </QueryClientProvider>
  );
  return render(tree);
}

describe("WeeklyOnlineLine (LUM-1038)", () => {
  beforeEach(() => {
    // The fixture's week ends 2026-12-13T23:00Z, so "hidden until" is 2026-12-20T23:00Z.
    // Pin the clock inside that week: on the real clock the hide had expired from
    // 2026-12-20T23:00Z and two tests failed on every branch (LUM-1102 merge, 2026-12-21).
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-16T12:00:00Z"));
    localStorage.clear();
    state.user = { id: "u1", role: "user" };
    state.fetchImpl = vi.fn(async () => resp());
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows last week's headline with a link to the page", async () => {
    mount();
    const line = await screen.findByTestId("weekly-online-line");
    expect(line).toHaveTextContent("Last week 2 of your questions went to Claude (online).");
    expect(screen.getByRole("link", { name: "See what went online" })).toHaveAttribute(
      "href",
      "/settings/online?week=1",
    );
    expect(state.fetchImpl.mock.calls[0]![0]).toMatch(/^\/api\/v1\/me\/online-activity\?week=1/);
  });

  it("closing hides it, stores the end of this week and a remount makes no request", async () => {
    const view = mount();
    await userEvent.click(await screen.findByRole("button", { name: "Hide until next week" }));
    expect(screen.queryByTestId("weekly-online-line")).not.toBeInTheDocument();
    // week_end of last week (2026-12-13T23:00Z) + 7 days
    expect(localStorage.getItem(KEY)).toBe("2026-12-20T23:00:00.000Z");
    view.unmount();
    state.fetchImpl.mockClear();
    mount();
    await new Promise((r) => setTimeout(r, 30));
    expect(state.fetchImpl).not.toHaveBeenCalled();
    expect(screen.queryByTestId("weekly-online-line")).not.toBeInTheDocument();
  });

  it("following the link hides it too", async () => {
    mount();
    await userEvent.click(await screen.findByRole("link", { name: "See what went online" }));
    expect(localStorage.getItem(KEY)).toBe("2026-12-20T23:00:00.000Z");
  });

  it("a week with no questions shows nothing and a remount asks nothing", async () => {
    state.fetchImpl = vi.fn(async () => resp({ online_questions: 0, local_questions: 0, by_model: [] }));
    const view = mount();
    await waitFor(() => expect(localStorage.getItem(KEY)).not.toBeNull());
    expect(screen.queryByTestId("weekly-online-line")).not.toBeInTheDocument();
    view.unmount();
    state.fetchImpl.mockClear();
    mount();
    await new Promise((r) => setTimeout(r, 30));
    expect(state.fetchImpl).not.toHaveBeenCalled();
  });

  it("a week with only local questions says none went online", async () => {
    state.fetchImpl = vi.fn(async () => resp({ online_questions: 0, by_model: [] }));
    mount();
    expect(await screen.findByTestId("weekly-online-line")).toHaveTextContent(
      "none of your chat questions went to an online AI model.",
    );
  });

  it("says how many had names and numbers hidden (LUM-1128)", async () => {
    state.fetchImpl = vi.fn(async () => resp({ cleaned_questions: 2 }));
    mount();
    expect(await screen.findByTestId("weekly-online-line")).toHaveTextContent(
      "went to Claude (online). All online questions went as text you had checked, with names and numbers hidden.",
    );
  });

  it("adds the record-start sentence when the record began mid-week", async () => {
    state.fetchImpl = vi.fn(async () => resp({ recorded_since: "2026-12-09T12:00:00Z" }));
    mount();
    expect(await screen.findByTestId("weekly-online-line")).toHaveTextContent(
      "Lumogis has kept this record since Wed 9 Dec.",
    );
  });

  it("renders nothing on an error", async () => {
    state.fetchImpl = vi.fn(async () => {
      throw new Error("boom");
    });
    mount();
    await waitFor(() => expect(state.fetchImpl).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("weekly-online-line")).not.toBeInTheDocument();
  });

  it("asks nothing when nobody is signed in", async () => {
    state.user = null;
    mount();
    await new Promise((r) => setTimeout(r, 30));
    expect(state.fetchImpl).not.toHaveBeenCalled();
  });
});
