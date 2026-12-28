// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-960 — Settings → Knowledge graph → "Background checks". The weekly button is
// offered only where Core's copy of the job is the right one to run.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { GraphModeToken } from "../../../src/api/knowledgeGraph";
import { REVIEW_QUEUE_QUERY_KEY, type KgJobStatus } from "../../../src/api/kgAdmin";
import { AccessTokenStore } from "../../../src/api/tokens";
import { KgJobsSection } from "../../../src/features/admin/KgJobsSection";
import { jsonResponse } from "../../helpers/jsonResponse";

let client: ApiClient;
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client }) }));
const notifyDone = vi.fn();
vi.mock("../../../src/copy/feedback", async (orig) => ({
  ...(await orig<typeof import("../../../src/copy/feedback")>()),
  notifyDone: (m: string) => notifyDone(m),
}));

const NEVER: KgJobStatus = {
  reconciliation: { last_run: null },
  weekly_quality: { last_run: null },
  deduplication: { last_run: null, running: false, last_auto_merged: null, last_queued_for_review: null, last_candidate_count: null, last_failed: false },
};

function mount(
  mode: GraphModeToken | undefined,
  status: KgJobStatus | (() => KgJobStatus) = NEVER,
  trigger?: () => Response,
) {
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.includes("/kg/trigger-weekly")) return trigger ? trigger() : jsonResponse(202, { status: "started" });
    if (u.includes("/kg/job-status")) return jsonResponse(200, typeof status === "function" ? status() : status);
    void init;
    return jsonResponse(404, {});
  });
  client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as unknown as typeof fetch });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidate = vi.spyOn(qc, "invalidateQueries");
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <KgJobsSection mode={mode} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const calls = (part: string) => fetchImpl.mock.calls.filter(([u]) => String(u).includes(part));
  return {
    posts: () => calls("/kg/trigger-weekly"),
    reads: () => calls("/kg/job-status").length,
    queueRefreshes: () =>
      invalidate.mock.calls.filter(([f]) => f?.queryKey === REVIEW_QUEUE_QUERY_KEY).length,
  };
}

const BUTTON = { name: "Run the weekly check now" };
const SUNDAY = "The knowledge graph runs this check every Sunday at 04:00 UTC.";
const OWN_SUNDAY = "Lumogis runs this check every Sunday.";

describe("KgJobsSection (LUM-960)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("never-run jobs read 'not yet'", async () => {
    mount("disabled");
    expect(await screen.findByText("Weekly check last ran not yet")).toBeInTheDocument();
    expect(screen.getByText("Duplicate search last ran not yet")).toBeInTheDocument();
    expect(screen.getByText("Catch-up last ran not yet")).toBeInTheDocument();
  });

  it.each([
    [2, "2 new questions"],
    [1, "1 new question"],
    [0, "no new questions"],
  ])("a finished duplicate search that added %i questions says so", async (queued, words) => {
    mount("inprocess", {
      ...NEVER,
      deduplication: { ...NEVER.deduplication, last_run: "2026-12-07T04:00:00Z", last_queued_for_review: queued },
    });
    expect(await screen.findByText(new RegExp(`^Duplicate search last ran .+: ${words}$`))).toBeInTheDocument();
  });

  it("a failed duplicate search says so instead of a count", async () => {
    mount("disabled", {
      ...NEVER,
      deduplication: { ...NEVER.deduplication, last_run: "2026-12-07T04:00:00Z", last_queued_for_review: 0, last_failed: true },
    });
    expect(await screen.findByText(/^Duplicate search failed .+\. The reason is in the server log\.$/)).toBeInTheDocument();
    expect(screen.queryByText(/new question/)).toBeNull();
  });

  it("says when the duplicate search is running now", async () => {
    mount("inprocess", { ...NEVER, deduplication: { ...NEVER.deduplication, running: true } });
    expect(await screen.findByText("Duplicate search is running now")).toBeInTheDocument();
  });

  it.each<[GraphModeToken, string]>([
    ["disabled", OWN_SUNDAY],
    ["inprocess", OWN_SUNDAY],
    ["service", SUNDAY],
  ])("mode %s shows its schedule, offers the button and posts", async (mode, schedule) => {
    const { posts } = mount(mode);
    await userEvent.click(await screen.findByRole("button", BUTTON));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect((posts()[0]![1] as RequestInit).method).toBe("POST");
    expect(notifyDone).toHaveBeenCalledWith("Weekly check started. It can take a few minutes.");
    expect(screen.getByText(schedule)).toBeInTheDocument();
  });

  it("a 503 says that the graph isn't answering", async () => {
    mount("service", NEVER, () => jsonResponse(503, { detail: { code: "graph_unavailable", message: "server words" } }));
    await userEvent.click(await screen.findByRole("button", BUTTON));
    expect(
      await screen.findByText("The knowledge graph isn't answering. Check that it is running and try again."),
    ).toBeInTheDocument();
  });

  it("a 409 explains that a duplicate search is already running", async () => {
    mount("disabled", NEVER, () => jsonResponse(409, { detail: "dedup in progress" }));
    await userEvent.click(await screen.findByRole("button", BUTTON));
    expect(await screen.findByText("A duplicate search is already running. Try again when it finishes.")).toBeInTheDocument();
  });

  it("unknown mode: neither the button nor the schedule line", async () => {
    mount(undefined);
    await screen.findByText("Weekly check last ran not yet");
    expect(screen.queryByRole("button", BUTTON)).toBeNull();
    expect(screen.queryByText(SUNDAY)).toBeNull();
    expect(screen.queryByText(OWN_SUNDAY)).toBeNull();
  });
});

describe("KgJobsSection follows a run", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });
  afterEach(() => vi.useRealTimers());

  const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
  const withDedup = (change: Partial<KgJobStatus["deduplication"]>): KgJobStatus => ({
    ...NEVER,
    deduplication: { ...NEVER.deduplication, ...change },
  });
  const press = async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await user.click(await screen.findByRole("button", BUTTON));
  };

  it("asks again while a run is going, then refreshes the waiting entries and stops", async () => {
    let status = withDedup({ running: true });
    const { reads, queueRefreshes } = mount("inprocess", () => status);
    await screen.findByText("Duplicate search is running now");
    expect(screen.getByRole("button", BUTTON)).toBeDisabled();
    await wait(6_500);
    expect(reads()).toBe(3);
    expect(queueRefreshes()).toBe(0);

    status = withDedup({ last_run: "2026-12-07T04:00:00Z", last_queued_for_review: 1 });
    await wait(3_000);
    expect(screen.getByText(/1 new question$/)).toBeInTheDocument();
    expect(screen.getByRole("button", BUTTON)).toBeEnabled();
    expect(queueRefreshes()).toBe(1);
    const after = reads();
    await wait(30_000);
    expect(reads()).toBe(after);
  });

  it("after a start it catches a run that shows up late", async () => {
    let status = NEVER;
    const { queueRefreshes } = mount("inprocess", () => status);
    await press();
    await wait(7_000);
    status = withDedup({ running: true });
    await wait(3_000);
    expect(screen.getByText("Duplicate search is running now")).toBeInTheDocument();
    status = withDedup({ last_run: "2026-12-07T04:00:00Z" });
    await wait(3_000);
    expect(queueRefreshes()).toBe(1);
  });

  it("a run that ends between two checks still refreshes the waiting entries", async () => {
    let status = NEVER;
    const { queueRefreshes } = mount("inprocess", () => status);
    await press();
    status = withDedup({ last_run: "2026-12-07T04:00:00Z" });
    await wait(3_000);
    expect(queueRefreshes()).toBe(1);
  });

  it("stops asking 20 seconds after a start when no run shows up", async () => {
    const { reads } = mount("inprocess");
    await press();
    await wait(25_000);
    const after = reads();
    expect(after).toBeGreaterThanOrEqual(7);
    await wait(30_000);
    expect(reads()).toBe(after);
  });
});
