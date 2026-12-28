// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1038 — the household view shows online counts per member and per model, nothing finer.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { HouseholdOnlineActivityResponse } from "../../../src/api/onlineActivity";

const state = { fetchImpl: vi.fn() };
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({
    client: {
      getJson: (path: string) =>
        path.startsWith("/api/v1/models")
          ? Promise.resolve({ models: [{ id: "claude", label: "Claude", is_local: false }] })
          : state.fetchImpl(path),
    },
  }),
  useUser: () => ({ id: "root", role: "admin" }),
}));

import { AdminOnlineActivityView } from "../../../src/features/admin/AdminOnlineActivityView";

const RESP: HouseholdOnlineActivityResponse = {
  week: 0,
  week_start: "2026-12-13T23:00:00Z",
  week_end: "2026-12-20T23:00:00Z",
  timezone: "Europe/Berlin",
  timezone_source: "saved",
  members: [
    { user_id: "u1", label: "Amy", online_questions: 3 },
    { user_id: "u2", label: null, online_questions: 0 },
  ],
  by_model: [
    { model: "claude", questions: 2 },
    { model: "retired-model", questions: 1 },
  ],
};

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/settings/online?view=household"]}>
        <AdminOnlineActivityView />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AdminOnlineActivityView (LUM-1038)", () => {
  it("lists members with 'A member' for a missing label, and models by friendly name or raw id", async () => {
    state.fetchImpl = vi.fn(async () => RESP);
    mount();
    const members = await screen.findAllByTestId("online-member-row");
    expect(members.map((r) => r.textContent)).toEqual(["Amy3", "A member0"]);
    const models = screen.getAllByTestId("online-model-row").map((r) => r.textContent);
    expect(models).toEqual(["Claude · online2", "retired-model1"]);
    expect(state.fetchImpl.mock.calls[0]![0]).toMatch(/^\/api\/v1\/admin\/online-activity\?week=0/);
  });

  it("says the page shows counts only, names the admin's zone, and has no local column", async () => {
    state.fetchImpl = vi.fn(async () => RESP);
    mount();
    expect(await screen.findByTestId("online-household-header")).toHaveTextContent(
      "This page shows how many questions went online, not which ones: no questions, chat names or times. Weeks run in your time zone (Europe/Berlin).",
    );
    expect(screen.getByRole("columnheader", { name: "Went online (your weeks)" })).toBeInTheDocument();
    expect(screen.queryByText(/answered on this computer|local/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/admins cannot see/i)).not.toBeInTheDocument();
  });

  it("shows how many had names and numbers hidden, only when there are any (LUM-1128)", async () => {
    state.fetchImpl = vi.fn(async () => RESP);
    const view = mount();
    await screen.findAllByTestId("online-member-row");
    expect(screen.queryByRole("columnheader", { name: "Names and numbers hidden" })).toBeNull();
    view.unmount();
    const [amy, other] = RESP.members;
    state.fetchImpl = vi.fn(async () => ({ ...RESP, members: [{ ...amy, cleaned_questions: 2 }, other] }));
    mount();
    expect(await screen.findByRole("columnheader", { name: "Names and numbers hidden" })).toBeInTheDocument();
    expect(screen.getAllByTestId("online-member-row").map((r) => r.textContent)).toEqual(["Amy32", "A member00"]);
  });

  it("flags the UTC fallback and shows an empty model list in words", async () => {
    state.fetchImpl = vi.fn(async () => ({ ...RESP, timezone: "UTC", timezone_source: "utc", by_model: [] }));
    mount();
    expect(await screen.findByTestId("online-household-header")).toHaveTextContent("UTC: no time zone was found");
    expect(screen.getByText("No question went to an online AI model.")).toBeInTheDocument();
  });

  it("shows an error alert when Core is unavailable", async () => {
    state.fetchImpl = vi.fn(async () => {
      throw new Error("boom");
    });
    mount();
    expect(await screen.findByRole("alert")).toHaveTextContent(/couldn't load what went online/i);
  });
});
