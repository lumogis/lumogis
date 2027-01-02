// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// /speaker/:requestId (LUM-907, narrowed by LUM-1120). Core decides every state and sentence of an
// approval; these tests cover what the page shows around them and which calls it makes. They do
// not re-test the server's rules (who may approve): the Python tests do. A speaker no longer
// hands a question to a phone, so the page has one card: the action, with Do it / Don't do it.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { ApiClient } from "../../../src/api/client";
import type { SpeakerRequestView } from "../../../src/api/speaker";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { SpeakerRequestPage } from "../../../src/features/speaker/SpeakerRequestPage";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const member = { id: "anna", email: "anna@home.lan", role: "user" as const };

function view(over: Partial<SpeakerRequestView> = {}): SpeakerRequestView {
  return {
    id: "r1",
    kind: "action",
    state: "open",
    action_words: "turn on light.kitchen",
    devices: [],
    utterance: "turn on the kitchen light",
    reason: "read_outside",
    speaker_label: "Kitchen",
    created_at: "2026-12-22T10:00:00Z",
    expires_at: "2026-12-23T10:00:00Z",
    ...over,
  };
}

function Where() {
  return <span data-testid="where">{useLocation().pathname}</span>;
}

function mount(server: (path: string, method: string) => Response, start = "/speaker/r1") {
  const calls: { method: string; path: string }[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "http://localhost").pathname;
    const method = init?.method ?? "GET";
    if (path === "/api/v1/auth/me") return jsonResponse(200, member);
    calls.push({ method, path });
    return server(path, method);
  });
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
  const { unmount } = render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <MemoryRouter initialEntries={[start]}>
        <Link to="/speaker/r2">next request</Link>
        <Link to="/speaker/r1">first request</Link>
        <Where />
        <Routes>
          <Route path="/documents" element={<p>documents page</p>} />
          <Route path="/chat" element={<p>chat page</p>} />
          <Route path="/speaker/:requestId" element={<SpeakerRequestPage />} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
  return Object.assign(calls, { unmount });
}

describe("SpeakerRequestPage", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    originalFetch = globalThis.fetch;
    seedSignedInDevice(member.id);
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("shows no empty quote when a recognised person asked", async () => {
    mount(() => jsonResponse(200, view({ utterance: null })));
    expect(await screen.findByText(/light\.kitchen/)).toBeInTheDocument();
    expect(screen.queryByTestId("speaker-said")).toBeNull();
  });

  it("W1: shows the action card with the utterance, the words, the outside-text warning, and runs it once", async () => {
    const calls = mount((path, method) => {
      if (method === "POST" && path.endsWith("/approve")) return jsonResponse(200, { done: true, words: "Done: turned on light.kitchen." });
      return jsonResponse(200, view());
    });
    expect(await screen.findByText("Someone at the Kitchen speaker said:")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "A speaker asked for something" })).toBeInTheDocument();
    expect(screen.getByText("turn on the kitchen light")).toBeInTheDocument();
    expect(screen.queryByText(/you asked/i)).toBeNull();
    expect(screen.getByTestId("speaker-action-words")).toHaveTextContent("turn on light.kitchen");
    expect(screen.getByTestId("speaker-read-outside")).toHaveTextContent("Only approve if this is what was said.");
    expect(screen.getByRole("button", { name: "Don't do it" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Do it" }));
    expect(await screen.findByText("Done.")).toBeInTheDocument();
    expect(calls.filter((c) => c.path.endsWith("/approve"))).toHaveLength(1);
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(["/api/v1/speaker-requests/r1/approve"]);
  });

  it("lists every device the request would operate", async () => {
    mount(() =>
      jsonResponse(
        200,
        view({
          devices: [
            { name: "Desk lamp (light.desk)", change: "brightness to 50 percent" },
            { name: "Ceiling light (light.ceiling)", change: "brightness to 50 percent" },
          ],
        }),
      ),
    );
    const rows = await screen.findAllByRole("listitem");
    expect(rows.map((r) => r.textContent)).toEqual([
      "Desk lamp (light.desk): brightness to 50 percent",
      "Ceiling light (light.ceiling): brightness to 50 percent",
    ]);
  });

  it("shows the server's words instead of Done when only part was done", async () => {
    const words = "Done: turned off light.desk. light.ceiling didn't work.";
    mount((_path, method) => {
      if (method === "POST") return jsonResponse(200, { done: true, partial: true, words });
      return jsonResponse(200, view());
    });
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));
    expect(await screen.findByText(words)).toBeInTheDocument();
    expect(screen.queryByText("Done.")).toBeNull();
  });

  it("carries no result over to the next request's page", async () => {
    mount((path, method) => {
      if (method === "POST") return jsonResponse(200, { done: true, words: "Done." });
      return jsonResponse(200, view({ id: path.endsWith("/r2") ? "r2" : "r1" }));
    });
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));
    expect(await screen.findByText("Done.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: "next request" }));
    expect(await screen.findByRole("button", { name: "Do it" })).toBeInTheDocument();
    expect(screen.queryByText("Done.")).toBeNull();
  });

  it("turning it down calls decline only", async () => {
    const calls = mount((path, method) => {
      if (method === "POST" && path.endsWith("/decline")) return jsonResponse(200, { declined: true });
      return jsonResponse(200, view());
    });
    await userEvent.click(await screen.findByRole("button", { name: "Don't do it" }));
    await screen.findByTestId("speaker-request");
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(["/api/v1/speaker-requests/r1/decline"]);
  });

  it("W2: no state of a request offers an answer or a read-aloud", async () => {
    // A stale server could still send a leftover field; the page must not render it.
    const states = ["open", "claimed", "done", "declined", "expired", "failed"] as const;
    for (const state of states) {
      const leftovers = { question: "what is on Anna's calendar", read_aloud: "available", conversation_id: "c9" };
      const calls = mount(() => jsonResponse(200, { ...view({ state }), ...leftovers }));
      await screen.findByTestId("speaker-request");
      expect(screen.queryByText(/get my answer/i)).toBeNull();
      expect(screen.queryByText(/read it aloud/i)).toBeNull();
      expect(screen.queryByText(/open the chat/i)).toBeNull();
      expect(screen.queryByRole("button", { name: /answer|aloud|chat|not me/i })).toBeNull();
      calls.unmount();
    }
  });

  it("says someone else got there first when the approval loses", async () => {
    mount((_path, method) => {
      if (method === "POST") return jsonResponse(409, { error: "taken" });
      return jsonResponse(200, view());
    });
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Someone else opened this.");
  });

  it("says it is off already when a step would have had to switch it on", async () => {
    mount((_path, method) => {
      if (method === "POST") return jsonResponse(409, { error: "is_off", words: "That's off already." });
      return jsonResponse(200, view());
    });
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That's off already.");
  });

  it("says that the device went offline before the approval", async () => {
    mount((_path, method) => {
      if (method === "POST") return jsonResponse(409, { error: "offline", words: "That device is offline." });
      return jsonResponse(200, view());
    });
    await userEvent.click(await screen.findByRole("button", { name: "Do it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That device is offline.");
  });

  it("shows what became of a request that is no longer open, without buttons", async () => {
    mount(() => jsonResponse(200, view({ state: "declined", action_words: null })));
    expect(await screen.findByTestId("speaker-state-line")).toHaveTextContent("This one was turned down.");
    expect(screen.queryByRole("button", { name: "Do it" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Don't do it" })).toBeNull();
  });

  it("W6: a request that answers 404 shows the not-for-you line, no buttons and no retry", async () => {
    mount(() => jsonResponse(404, { detail: "not_found" }));
    expect(await screen.findByText(/isn't there, or it isn't for you/i)).toBeInTheDocument();
    expect(screen.queryByText(/said/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Do it" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Don't do it" })).toBeNull();
    expect(screen.queryByRole("button", { name: /try again/i })).toBeNull();
  });

  it.each(["open", "claimed", "done", "declined", "expired", "failed"] as const)(
    "offers one Close button when the request is %s",
    async (state) => {
      mount(() => jsonResponse(200, view({ state })));
      await screen.findByTestId("speaker-request");
      expect(screen.getAllByRole("button", { name: "Close" })).toHaveLength(1);
    },
  );

  it.each(["done", "declined", "expired"] as const)("does not say it waits for a yes when %s", async (state) => {
    mount(() => jsonResponse(200, view({ state })));
    await screen.findByTestId("speaker-request");
    expect(screen.queryByText(/waits for you to say yes/)).toBeNull();
  });

  it("offers Close while loading", async () => {
    mount(() => new Promise<Response>(() => {}) as unknown as Response);
    expect(await screen.findByRole("button", { name: "Close" })).toBeInTheDocument();
    expect(screen.queryByTestId("speaker-request")).toBeNull();
  });

  it.each([404, 500])("offers Close when loading answers %s", async (status) => {
    mount(() => jsonResponse(status, { detail: "nope" }));
    await screen.findByText("Something went wrong", undefined, { timeout: 5000 });
    expect(screen.getAllByRole("button", { name: "Close" })).toHaveLength(1);
  });

  it("Close goes back to the page the person came from", async () => {
    mount(() => jsonResponse(200, view({ state: "done" })), "/documents");
    await userEvent.click(screen.getByRole("link", { name: "first request" }));
    await screen.findByTestId("speaker-request");
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByTestId("where")).toHaveTextContent("/documents");
  });

  it("Close on a page opened directly goes to the chat, and declines nothing", async () => {
    const calls = mount(() => jsonResponse(200, view()));
    await screen.findByTestId("speaker-request");
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByTestId("where")).toHaveTextContent("/chat");
    expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
  });
});
