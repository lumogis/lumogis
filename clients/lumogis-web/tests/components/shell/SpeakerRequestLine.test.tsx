// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The line for a speaker that waits for a yes (LUM-907). Who may see a request is Core's rule
// and is tested there; these cover when the line shows and when it must not.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { onlineManager, useQueryClient, type QueryClient } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { ApiClient } from "../../../src/api/client";
import { OPEN_SPEAKER_REQUESTS_KEY } from "../../../src/api/speaker";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { SpeakerRequestLine } from "../../../src/components/shell/SpeakerRequestLine";
import { SpeakerRequestPage } from "../../../src/features/speaker/SpeakerRequestPage";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const TEXT = "A speaker is waiting for your yes.";
const LIST = "/api/v1/speaker-requests";
const waiting = { requests: [{ id: "r1", expires_at: "2026-12-27T10:00:00Z" }] };

let queries: QueryClient;
function Grab(): null {
  queries = useQueryClient();
  return null;
}

function mount({
  role = "admin",
  path = "/",
  server = () => jsonResponse(200, waiting),
}: {
  role?: "admin" | "user";
  path?: string;
  server?: (path: string, method: string) => Response;
} = {}) {
  const calls: string[] = [];
  const me = { id: "anna", email: "anna@home.lan", role };
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const requested = new URL(String(input), "http://localhost").pathname;
    if (requested === "/api/v1/auth/me") return jsonResponse(200, me);
    calls.push(requested);
    return server(requested, init?.method ?? "GET");
  });
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
  render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <Grab />
      <MemoryRouter initialEntries={[path]}>
        <SpeakerRequestLine />
        <Routes>
          <Route path="/" element={<p>home</p>} />
          <Route path="/speaker/:requestId" element={<SpeakerRequestPage />} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
  return calls;
}

const poll = (): Promise<void> => queries.refetchQueries({ queryKey: OPEN_SPEAKER_REQUESTS_KEY });

describe("SpeakerRequestLine", () => {
  beforeEach(() => seedSignedInDevice("anna"));
  afterEach(() => {
    onlineManager.setOnline(true);
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("tells an admin and links to the request", async () => {
    mount();
    expect(await screen.findByText(TEXT)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Look at it" })).toHaveAttribute("href", "/speaker/r1");
    expect(screen.getByRole("complementary", { name: "Speaker request" })).toBeInTheDocument();
  });

  it("asks nothing for a member", async () => {
    const calls = mount({ role: "user" });
    expect(await screen.findByText("home")).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(calls).toEqual([]);
    expect(screen.queryByText(TEXT)).toBeNull();
  });

  it("shows nothing when no request is open", async () => {
    const calls = mount({ server: () => jsonResponse(200, { requests: [] }) });
    await waitFor(() => expect(calls).toContain(LIST));
    expect(screen.queryByText(TEXT)).toBeNull();
  });

  it("shows a request that appears later, by itself", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let open = false;
    const calls = mount({
      server: () => jsonResponse(200, open ? waiting : { requests: [] }),
    });
    await waitFor(() => expect(calls).toContain(LIST));
    expect(screen.queryByText(TEXT)).toBeNull();
    open = true;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(await screen.findByText(TEXT)).toBeInTheDocument();
  });

  it("drops the line when a later look fails", async () => {
    let fail = false;
    mount({ server: () => (fail ? jsonResponse(500, {}) : jsonResponse(200, waiting)) });
    await screen.findByText(TEXT);
    fail = true;
    await poll();
    await waitFor(() => expect(screen.queryByText(TEXT)).toBeNull());
  });

  it("drops the line while offline", async () => {
    mount();
    await screen.findByText(TEXT);
    onlineManager.setOnline(false);
    void poll();
    await waitFor(() => expect(screen.queryByText(TEXT)).toBeNull());
  });

  it("stays off a request page", async () => {
    const calls = mount({
      path: "/speaker/r1",
      server: (path) =>
        path === LIST ? jsonResponse(200, waiting) : jsonResponse(404, { detail: "not_found" }),
    });
    await waitFor(() => expect(calls).toContain(LIST));
    expect(await screen.findByText(/isn't there/)).toBeInTheDocument();
    expect(screen.queryByText(TEXT)).toBeNull();
  });

  it("looks again once a request was answered", async () => {
    let answered = false;
    const calls = mount({
      path: "/speaker/r1",
      server: (path, method) => {
        if (method === "POST") {
          answered = true;
          return jsonResponse(200, { done: true, words: "Done." });
        }
        if (path === LIST) return jsonResponse(200, answered ? { requests: [] } : waiting);
        return jsonResponse(200, {
          id: "r1",
          kind: "action",
          state: answered ? "done" : "open",
          action_words: "turn on light.kitchen",
          utterance: null,
          reason: "ask_mode",
          speaker_label: "Kitchen",
          created_at: "2026-12-27T09:58:00Z",
          expires_at: "2026-12-27T10:00:00Z",
        });
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));
    await waitFor(() => expect(calls.filter((c) => c === LIST)).toHaveLength(2));
    expect(queries.getQueryData(OPEN_SPEAKER_REQUESTS_KEY)).toEqual({ requests: [] });
  });
});
