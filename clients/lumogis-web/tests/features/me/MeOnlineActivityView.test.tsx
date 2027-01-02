// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1038 — the member's What went online page, from a mocked client. The numbers and week
// bounds are computed by Core and proven by pytest; this file checks what the page shows for
// the fields Core sends, and which request it makes.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { OnlineActivityResponse } from "../../../src/api/onlineActivity";

const state = { fetchImpl: vi.fn() };
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({
    client: {
      getJson: (path: string) =>
        path.startsWith("/api/v1/models")
          ? Promise.resolve({
              models: [
                { id: "claude", label: "Claude", is_local: false },
                { id: "llama", label: "Llama 3.2", is_local: true },
              ],
            })
          : state.fetchImpl(path),
    },
  }),
  useUser: () => ({ id: "u1", role: "user" }),
}));

import { MeOnlineActivityView } from "../../../src/features/me/MeOnlineActivityView";

function resp(over: Partial<OnlineActivityResponse> = {}): OnlineActivityResponse {
  return {
    week: 0,
    week_start: "2026-12-13T23:00:00Z",
    week_end: "2026-12-20T23:00:00Z",
    timezone: "Europe/Berlin",
    timezone_source: "saved",
    online_questions: 4,
    local_questions: 38,
    by_model: [{ model: "claude", questions: 4 }],
    kinds: [{ kind: "library", questions: 2 }],
    chats: [
      {
        conversation_id: "c-1",
        title: "Lease questions",
        answers: 3,
        models: ["claude"],
        last_at: "2026-12-15T10:00:00Z",
        kept_local_sent: true,
      },
    ],
    more_chats: 2,
    other_online: 1,
    recorded_since: null,
    lookup_models: ["claude"],
    connected_app_last_used_at: null,
    background_online: [],
    checks_failed: [],
    ...over,
  };
}

function mount(entry = "/settings/online") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[entry]}>
        <MeOnlineActivityView />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("MeOnlineActivityView (LUM-1038)", () => {
  it("opens on this week so far and asks Core for week 0 with the browser zone", async () => {
    state.fetchImpl = vi.fn(async () => resp());
    mount();
    expect(await screen.findByTestId("online-headline")).toHaveTextContent(
      "This week so far 4 of your questions went to Claude (online).",
    );
    expect(state.fetchImpl.mock.calls[0]![0]).toMatch(/^\/api\/v1\/me\/online-activity\?week=0&tz=/);
  });

  it("opens last week from ?week=1 and sends the zone the address names", async () => {
    state.fetchImpl = vi.fn(async () => resp({ week: 1 }));
    mount("/settings/online?week=1&tz=UTC");
    expect(await screen.findByTestId("online-headline")).toHaveTextContent("Last week 4 of your questions");
    expect(state.fetchImpl).toHaveBeenCalledWith("/api/v1/me/online-activity?week=1&tz=UTC");
  });

  it("the week switch asks for the other week", async () => {
    state.fetchImpl = vi.fn(async (path: string) => resp({ week: path.includes("week=1") ? 1 : 0 }));
    mount();
    await screen.findByTestId("online-headline");
    await userEvent.click(screen.getByRole("button", { name: "Last week" }));
    await waitFor(() => expect(state.fetchImpl.mock.calls.some(([p]) => String(p).includes("week=1"))).toBe(true));
  });

  it("lists the chats with a link, the warning mark and the 'and N more' line", async () => {
    state.fetchImpl = vi.fn(async () => resp());
    mount();
    const row = await screen.findByTestId("online-chat-row");
    expect(within(row).getByRole("link", { name: "Lease questions" })).toHaveAttribute("href", "/chat/c-1");
    expect(within(row).getByTestId("route-icon")).toHaveAttribute("data-warning", "true");
    expect(within(row).getByText("Claude · online")).toBeInTheDocument();
    expect(screen.getByText("and 2 more chats")).toBeInTheDocument();
  });

  it("shows the remainder, the look-up, sent-with and admin lines", async () => {
    state.fetchImpl = vi.fn(async () => resp());
    mount();
    await screen.findByTestId("online-headline");
    expect(screen.queryByText(/names and numbers hidden\.$/)).toBeNull();
    expect(screen.getByText("The other 38 were answered on this computer.")).toBeInTheDocument();
    expect(screen.getByText(/^Sent with them: parts of your documents \(2\)/)).toBeInTheDocument();
    expect(screen.getByText(/can also look things up in your Lumogis while answering/)).toBeInTheDocument();
    expect(screen.getByText(/^One more is not in a chat listed here/)).toBeInTheDocument();
    expect(screen.getByText(/Your household admin can see how many of your questions went online/)).toBeInTheDocument();
  });

  it("says how many went with names and numbers hidden (LUM-1128)", async () => {
    state.fetchImpl = vi.fn(async () => resp({ cleaned_questions: 1 }));
    mount();
    expect(
      await screen.findByText("Of the online questions, 1 went as text you had checked, with names and numbers hidden."),
    ).toBeInTheDocument();
  });

  it("explains a record that began mid-week, and a failed side check", async () => {
    state.fetchImpl = vi.fn(async () =>
      resp({ recorded_since: "2026-12-16T00:00:00Z", checks_failed: ["connected_apps"] }),
    );
    mount();
    expect(await screen.findByTestId("online-recorded-since")).toHaveTextContent(
      "Lumogis has kept this record since Wed 16 Dec.",
    );
    expect(screen.getByText("Lumogis couldn't check connected AI apps this time.")).toBeInTheDocument();
  });

  it("the zone line names the zone and, until a zone is saved, links to Notifications", async () => {
    state.fetchImpl = vi.fn(async () => resp({ timezone_source: "browser" }));
    mount();
    const zone = await screen.findByTestId("online-zone");
    expect(zone).toHaveTextContent("Weeks run Monday to Sunday (Europe/Berlin).");
    expect(zone).toHaveTextContent("The Monday notification goes by the server's clock until you set your time zone.");
    expect(within(zone).getByRole("link", { name: "Set your time zone" })).toHaveAttribute("href", "/settings/notifications");
  });

  it("a saved zone shows no UTC note", async () => {
    state.fetchImpl = vi.fn(async () => resp());
    mount();
    expect(await screen.findByTestId("online-zone")).not.toHaveTextContent("Monday notification");
  });

  it("shows an error alert when Core is unavailable", async () => {
    state.fetchImpl = vi.fn(async () => {
      throw new Error("boom");
    });
    mount();
    expect(await screen.findByRole("alert")).toHaveTextContent(/couldn't load what went online/i);
  });
});
