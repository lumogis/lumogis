// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-56 — Admin → Web search. The server computes the state and which buttons exist
// (`turn_on`, `turn_off`, `household_level_allows`, `config_written`); these tests only
// check that the page follows them, reads the disclosure before it posts, and polls while
// Core restarts. Whether a member can really search is proven by the backend tests.

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import {
  WEB_SEARCH_POLL_MS,
  type AdminWebSearchStatus,
  type WebSearchBlock,
  type WebSearchState,
} from "../../../src/api/webSearch";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { WEB_SEARCH_TURN_ON_DISCLOSURE } from "../../../src/copy/disclosures";
import { AdminWebSearchView } from "../../../src/features/admin/AdminWebSearchView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const adminUser = { id: "admin1", email: "a@home.lan", role: "admin" as const };
const BASE = "/api/v1/admin/web-search";

type Call = { method: string; path: string; body: unknown };
type Reply = AdminWebSearchStatus | "error";

/** A status as the server sends it: the buttons follow the state on a Release install. */
function status(state: WebSearchState, over: Partial<AdminWebSearchStatus> = {}): AdminWebSearchStatus {
  const transient = state === "starting" || state === "stopping";
  const canOn = state === "off" || state === "start_failed";
  const canOff = state === "on" || state === "unreachable" || state === "start_failed" || state === "stop_failed";
  const block = (available: boolean, already: WebSearchBlock): WebSearchBlock | null =>
    available ? null : transient ? "busy" : already;
  return {
    state,
    install_kind: "release",
    turn_on: { available: canOn, block: block(canOn, "already_on") },
    turn_off: { available: canOff, block: block(canOff, "already_off") },
    failed_code: null,
    config_written: true,
    household_level_allows: true,
    ...over,
  };
}

function serve(next: () => Reply, writes: Record<string, () => Response> = {}) {
  const calls: Call[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = new URL(String(input), "http://localhost").pathname;
    calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (path === "/api/v1/auth/me") return jsonResponse(200, adminUser);
    if (path === BASE && method === "GET") {
      const r = next();
      if (r === "error") throw new TypeError("Failed to fetch");
      return jsonResponse(200, r);
    }
    const w = writes[`${method} ${path}`];
    if (w) return w();
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
  globalThis.fetch = fetchImpl;
  return { fetchImpl, calls };
}

function renderView(fetchImpl: typeof fetch) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  render(
    <MemoryRouter>
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <AdminWebSearchView />
      </AuthProvider>
    </MemoryRouter>,
  );
}

const gets = (calls: Call[]) => calls.filter((c) => c.method === "GET" && c.path === BASE).length;
const posts = (calls: Call[]) => calls.filter((c) => c.method === "POST");

const LEVEL_LINE =
  "Members can't search yet: the household privacy level does not allow online lookups. Change it in Settings → Privacy.";

describe("AdminWebSearchView", () => {
  let originalFetch: typeof fetch;

  beforeEach(() => {
    seedSignedInDevice("admin1");
    originalFetch = globalThis.fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  const HEADLINES: [WebSearchState, string, string[]][] = [
    ["off", "Web search is off.", ["Turn on"]],
    ["on", "Web search is on.", ["Turn off"]],
    ["starting", "Web search is starting. The first time can take a few minutes.", []],
    ["stopping", "Web search is turning off.", []],
    ["start_failed", "Web search could not be turned on.", ["Retry turn on", "Turn off"]],
    ["stop_failed", "Web search could not be turned off.", ["Retry turn off"]],
    ["unreachable", "Web search is on, but Lumogis cannot reach the search service.", ["Turn off"]],
  ];
  for (const [state, headline, buttons] of HEADLINES) {
    it(`${state}: says "${headline}" with buttons ${buttons.join(" + ") || "none"}`, async () => {
      const { fetchImpl } = serve(() => status(state));
      renderView(fetchImpl);
      await screen.findByText(headline);
      const labels = ["Turn on", "Retry turn on", "Turn off", "Retry turn off"];
      const present = labels.filter((l) => screen.queryByRole("button", { name: l }) !== null);
      expect(present.sort()).toEqual([...buttons].sort());
    });
  }

  it("says the memory it uses, and that Lumogis restarts and open chats pause, before the buttons", async () => {
    const { fetchImpl } = serve(() => status("off"));
    renderView(fetchImpl);
    await screen.findByText("Web search is off.");
    expect(screen.getByText("Uses about half a gigabyte of memory.")).toBeTruthy();
    const note = screen.getByTestId("web-search-restart-note");
    expect(note.textContent).toBe("Turning web search on or off restarts Lumogis for a moment, and open chats pause.");
    const button = screen.getByRole("button", { name: "Turn on" });
    expect(note.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("a blocked install says why, in words, and has no button", async () => {
    const { fetchImpl } = serve(() =>
      status("off", { turn_on: { available: false, block: "compose_too_old" }, turn_off: { available: false, block: "already_off" } }),
    );
    renderView(fetchImpl);
    expect(await screen.findByText(/does not include web search/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Turn on" })).toBeNull();
    expect(screen.queryByTestId("web-search-restart-note")).toBeNull();
  });

  it.each<[WebSearchBlock, RegExp]>([
    ["checkout", /source checkout/],
    ["stack_control_unreachable", /cannot reach its helper/],
    ["env_unwritable", /cannot change its settings file/],
    ["busy", /Another part is changing right now/],
  ])("block %s has its own sentence", async (block, text) => {
    const { fetchImpl } = serve(() =>
      status("off", { turn_on: { available: false, block }, turn_off: { available: false, block: "already_off" } }),
    );
    renderView(fetchImpl);
    expect(await screen.findByText(text)).toBeTruthy();
  });

  it("a failed start says why in words", async () => {
    const { fetchImpl } = serve(() => status("start_failed", { failed_code: "timeout" }));
    renderView(fetchImpl);
    expect(await screen.findByTestId("web-search-failed")).toHaveTextContent("It took too long");
  });

  it("config_written false shows the needs-attention settings-file line", async () => {
    const { fetchImpl } = serve(() => status("on", { config_written: false }));
    renderView(fetchImpl);
    expect(await screen.findByTestId("web-search-config-unwritten")).toHaveTextContent(
      "could not write the search service's settings file",
    );
  });

  it("config_written true: no settings-file line", async () => {
    const { fetchImpl } = serve(() => status("on"));
    renderView(fetchImpl);
    await screen.findByText("Web search is on.");
    expect(screen.queryByTestId("web-search-config-unwritten")).toBeNull();
  });

  it("household_level_allows false: the exact line, with Settings → Privacy linking to /settings/privacy", async () => {
    const { fetchImpl } = serve(() => status("on", { household_level_allows: false }));
    renderView(fetchImpl);
    const line = await screen.findByTestId("web-search-level");
    expect(line.textContent).toBe(LEVEL_LINE);
    expect(within(line).getByRole("link", { name: "Settings → Privacy" })).toHaveAttribute("href", "/settings/privacy");
  });

  it("household_level_allows true: no part of that line is on the page", async () => {
    const { fetchImpl } = serve(() => status("on", { household_level_allows: true }));
    renderView(fetchImpl);
    await screen.findByText("Web search is on.");
    expect(screen.queryByTestId("web-search-level")).toBeNull();
    expect(document.body.textContent).not.toContain("Members can't search yet");
    expect(screen.queryByRole("link", { name: "Settings → Privacy" })).toBeNull();
  });

  it("Turn on opens the disclosure and posts {confirm: true} only after Confirm", async () => {
    let on = false;
    const { fetchImpl, calls } = serve(() => (on ? status("starting") : status("off")), {
      [`POST ${BASE}/enable`]: () => {
        on = true;
        return jsonResponse(202, { state: "starting" });
      },
    });
    renderView(fetchImpl);
    fireEvent.click(await screen.findByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toContain(WEB_SEARCH_TURN_ON_DISCLOSURE);
    expect(posts(calls)).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: "Yes, turn on" }));
    await screen.findByText("Web search is starting. The first time can take a few minutes.");
    expect(posts(calls)).toEqual([{ method: "POST", path: `${BASE}/enable`, body: { confirm: true } }]);
  });

  it("Cancel on the disclosure sends nothing", async () => {
    const { fetchImpl, calls } = serve(() => status("off"));
    renderView(fetchImpl);
    fireEvent.click(await screen.findByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(posts(calls)).toHaveLength(0);
  });

  it("Turn off asks first (and says Lumogis restarts), then posts {}", async () => {
    let off = false;
    const { fetchImpl, calls } = serve(() => (off ? status("stopping") : status("on")), {
      [`POST ${BASE}/disable`]: () => {
        off = true;
        return jsonResponse(202, { state: "stopping" });
      },
    });
    renderView(fetchImpl);
    fireEvent.click(await screen.findByRole("button", { name: "Turn off" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toContain("restarts for a moment");
    expect(posts(calls)).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: "Yes, turn off" }));
    await screen.findByText("Web search is turning off.");
    expect(posts(calls)).toEqual([{ method: "POST", path: `${BASE}/disable`, body: {} }]);
  });

  it("a 409 busy shows a message and refreshes the status", async () => {
    const { fetchImpl, calls } = serve(() => status("off"), {
      [`POST ${BASE}/enable`]: () => jsonResponse(409, { detail: "busy" }),
    });
    renderView(fetchImpl);
    fireEvent.click(await screen.findByRole("button", { name: "Turn on" }));
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Yes, turn on" }));
    expect(await screen.findByText(/starting or stopping/)).toBeTruthy();
    await waitFor(() => expect(gets(calls)).toBeGreaterThanOrEqual(2));
  });

  describe("polling", () => {
    it("polls every 5 s while starting, through failed requests, and stops once on", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const script: Reply[] = [status("starting"), "error", "error", status("starting"), status("on"), status("on")];
      let i = 0;
      const { fetchImpl, calls } = serve(() => script[Math.min(i++, script.length - 1)]!);
      renderView(fetchImpl);
      await screen.findByText("Web search is starting. The first time can take a few minutes.");
      expect(gets(calls)).toBe(1);
      expect(WEB_SEARCH_POLL_MS).toBe(5000);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(WEB_SEARCH_POLL_MS - 100);
      });
      expect(gets(calls)).toBe(1);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
      });
      expect(gets(calls)).toBe(2);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(WEB_SEARCH_POLL_MS * 4);
      });
      await screen.findByText("Web search is on.");
      const settled = gets(calls);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(WEB_SEARCH_POLL_MS * 3);
      });
      expect(gets(calls)).toBe(settled);
    });

    it("does not poll in a settled state", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const { fetchImpl, calls } = serve(() => status("off"));
      renderView(fetchImpl);
      await screen.findByText("Web search is off.");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(WEB_SEARCH_POLL_MS * 3);
      });
      expect(gets(calls)).toBe(1);
    });
  });
});
