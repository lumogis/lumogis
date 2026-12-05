// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Sign out everywhere" on Settings → Profile (LUM-917). The server half (what logout-all revokes)
// is proven in orchestrator/tests/test_account_state_cascade.py and the live Postgres file; here
// only the client's behaviour: the confirmation copy, one call, flash then logout(), and that a
// failure keeps the member signed in.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { MeProfileView } from "../../../src/features/me/MeProfileView";
import { signOutEverywhereConsequence } from "../../../src/features/me/mcpTokenDisplay";
import { jsonResponse } from "../../helpers/jsonResponse";

const LOGOUT_ALL = "/api/v1/me/logout-all";
const FLASH = "Signed out on every device. Sign in again to continue.";
const tokenRow = (id: string) => ({
  id,
  label: id,
  created_at: "2026-01-01T00:00:00Z",
  scopes: ["mcp:read"],
});

type Handler = (url: string, init?: RequestInit) => Response | Promise<Response> | undefined;

describe("SignOutEverywhereSection", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    originalFetch = globalThis.fetch;
    sessionStorage.clear();
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
    sessionStorage.clear();
  });

  const member = { id: "u1", email: "u@home.lan", role: "user" as const };

  // AuthProvider.logout() posts /auth/logout through the global fetch, not the ApiClient's.
  let logoutPosts: ReturnType<typeof vi.fn>;

  /** `extra` answers first; then the default member/token/logout answers. */
  function mount(extra: Handler = () => undefined, tokens: () => Response = () => jsonResponse(200, [])) {
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const u = String(input);
      const custom = await extra(u, init);
      if (custom) return custom;
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, member);
      if (u.includes("/api/v1/me/mcp-tokens")) return tokens();
      if (u.includes("/api/v1/auth/logout")) return jsonResponse(200, { ok: true });
      return jsonResponse(404, {});
    });
    logoutPosts = vi.fn(async () => jsonResponse(200, { ok: true }));
    globalThis.fetch = logoutPosts as unknown as typeof fetch;
    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
    render(
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <MeProfileView />
      </AuthProvider>,
    );
    return { fetchImpl, store };
  }
  const calls = (f: ReturnType<typeof vi.fn>, part: string, method?: string) =>
    f.mock.calls.filter(
      (c) =>
        String(c[0]).includes(part) &&
        (method === undefined || ((c[1] as RequestInit | undefined)?.method ?? "GET") === method),
    );

  /** The tab ends up signed out, and the flash the sign-in form shows is waiting for it. */
  async function signedOut() {
    expect(await screen.findByText("Not signed in.")).toBeInTheDocument();
    expect(sessionStorage.getItem("lumogis_login_flash")).toBe(FLASH);
  }

  async function openDialog(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText("u@home.lan");
    await user.click(screen.getByTestId("sign-out-everywhere-open"));
    return screen.findByTestId("sign-out-everywhere-consequence");
  }

  it("W1 renders the section and does not fetch the token list before opening", async () => {
    const { fetchImpl } = mount();
    await screen.findByText("u@home.lan");
    expect(screen.getByRole("heading", { name: "Sign out everywhere" })).toBeInTheDocument();
    expect(screen.getByText(/Lost a phone, or think someone else/i)).toBeInTheDocument();
    expect(calls(fetchImpl, "/me/mcp-tokens")).toHaveLength(0);
  });

  it("W2 opening the dialog fetches the tokens and shows their count", async () => {
    const { fetchImpl } = mount(undefined, () => jsonResponse(200, [tokenRow("a"), tokenRow("b")]));
    const el = await openDialog(userEvent.setup());
    await waitFor(() => expect(el).toHaveTextContent("2 connected AI app tokens (MCP)"));
    expect(calls(fetchImpl, "/me/mcp-tokens")).toHaveLength(1);
  });

  it("W3 exactly one token reads in the singular", async () => {
    mount(undefined, () => jsonResponse(200, [tokenRow("a")]));
    const el = await openDialog(userEvent.setup());
    await waitFor(() => expect(el).toHaveTextContent("1 connected AI app token (MCP) stops"));
  });

  it.each([
    ["a failing list", () => jsonResponse(500, {})],
    ["an empty list", () => jsonResponse(200, [])],
  ])("W4 %s gives the generic sentence with no number", async (_n, tokens) => {
    mount(undefined, tokens);
    const el = await openDialog(userEvent.setup());
    await waitFor(() => expect(el).toHaveTextContent("Any connected AI app tokens (MCP) you hold stop working"));
    expect(el.textContent).not.toMatch(/\d/);
  });

  it("W5 Cancel closes the dialog without calling anything", async () => {
    const { fetchImpl } = mount();
    const user = userEvent.setup();
    await openDialog(user);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByTestId("sign-out-everywhere-consequence")).toBeNull());
    expect(calls(fetchImpl, LOGOUT_ALL)).toHaveLength(0);
    expect(calls(logoutPosts, "/api/v1/auth/logout")).toHaveLength(0);
  });

  it("W6 focus starts on Cancel, not on the confirm button", async () => {
    mount();
    await openDialog(userEvent.setup());
    const cancel = screen.getByRole("button", { name: "Cancel" });
    await waitFor(() => expect(document.activeElement).toBe(cancel));
    expect(document.activeElement).not.toBe(screen.getByTestId("sign-out-everywhere-confirm"));
  });

  it("W7 confirm calls logout-all once, then signs out with the flash, even if every later call 401s", async () => {
    let revoked = false;
    const { fetchImpl } = mount((u, init) => {
      if (u.includes(LOGOUT_ALL) && init?.method === "POST") {
        revoked = true;
        return new Response(null, { status: 204 });
      }
      // Like the real server after logout-all: the access token and the refresh session are dead.
      if (revoked && !u.includes("/api/v1/auth/logout")) return jsonResponse(401, { detail: "no" });
      return undefined;
    });
    const user = userEvent.setup();
    await openDialog(user);
    await user.click(screen.getByTestId("sign-out-everywhere-confirm"));

    await signedOut();
    expect(calls(fetchImpl, LOGOUT_ALL, "POST")).toHaveLength(1);
    expect(calls(logoutPosts, "/api/v1/auth/logout", "POST")).toHaveLength(1);
    // No invalidate: nothing asks for the token list again after logout-all.
    const order = fetchImpl.mock.calls.map((c) => String(c[0]));
    const after = order.slice(order.findIndex((u) => u.includes(LOGOUT_ALL)) + 1);
    expect(after.some((u) => u.includes("/me/mcp-tokens"))).toBe(false);
  });

  it("W8 a double click still sends one logout-all, and Cancel is disabled while it is pending", async () => {
    let release: (r: Response) => void = () => undefined;
    const { fetchImpl } = mount((u, init) => {
      if (u.includes(LOGOUT_ALL) && init?.method === "POST") {
        return new Promise<Response>((resolve) => {
          release = resolve;
        });
      }
      return undefined;
    });
    const user = userEvent.setup();
    await openDialog(user);
    const confirm = screen.getByTestId("sign-out-everywhere-confirm");
    await user.dblClick(confirm);
    await waitFor(() => expect(calls(fetchImpl, LOGOUT_ALL, "POST")).toHaveLength(1));
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    expect(confirm).toBeDisabled();
    release(new Response(null, { status: 204 }));
    await signedOut();
    expect(calls(fetchImpl, LOGOUT_ALL, "POST")).toHaveLength(1);
  });

  it("W9 a 500 shows an alert, keeps the dialog open and the member signed in", async () => {
    mount((u, init) =>
      u.includes(LOGOUT_ALL) && init?.method === "POST" ? jsonResponse(500, { detail: "boom" }) : undefined,
    );
    const user = userEvent.setup();
    await openDialog(user);
    await user.click(screen.getByTestId("sign-out-everywhere-confirm"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Nothing was changed");
    expect(calls(logoutPosts, "/api/v1/auth/logout")).toHaveLength(0);
    expect(screen.getByTestId("sign-out-everywhere-consequence")).toBeInTheDocument();
    expect(screen.getByText("u@home.lan")).toBeInTheDocument();
  });

  it("W10 a lost answer does not claim nothing was changed", async () => {
    mount((u, init) => {
      if (u.includes(LOGOUT_ALL) && init?.method === "POST") throw new TypeError("network down");
      return undefined;
    });
    const user = userEvent.setup();
    await openDialog(user);
    await user.click(screen.getByTestId("sign-out-everywhere-confirm"));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("did not answer");
    expect(alert).not.toHaveTextContent("Nothing was changed");
    expect(calls(logoutPosts, "/api/v1/auth/logout")).toHaveLength(0);
    expect(screen.getByTestId("sign-out-everywhere-consequence")).toBeInTheDocument();
  });

  it("W11 an expired access token refreshes once and the replay signs out", async () => {
    let logoutAllCalls = 0;
    mount((u, init) => {
      if (u.includes(LOGOUT_ALL) && init?.method === "POST") {
        logoutAllCalls += 1;
        return logoutAllCalls === 1 ? jsonResponse(401, { detail: "expired" }) : new Response(null, { status: 204 });
      }
      if (u.includes("/api/v1/auth/refresh")) return jsonResponse(200, { access_token: "fresh", user: member });
      return undefined;
    });
    const user = userEvent.setup();
    await openDialog(user);
    await user.click(screen.getByTestId("sign-out-everywhere-confirm"));
    await signedOut();
    expect(logoutAllCalls).toBe(2);
    expect(calls(logoutPosts, "/api/v1/auth/logout", "POST")).toHaveLength(1);
  });

  it("W13 a 503 says sign-in is off and keeps the member signed in", async () => {
    mount((u, init) =>
      u.includes(LOGOUT_ALL) && init?.method === "POST" ? jsonResponse(503, { detail: "sessions API requires AUTH_ENABLED=true" }) : undefined,
    );
    const user = userEvent.setup();
    await openDialog(user);
    await user.click(screen.getByTestId("sign-out-everywhere-confirm"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Sign-in is off on this Lumogis");
    expect(calls(logoutPosts, "/api/v1/auth/logout")).toHaveLength(0);
  });

  it("W13b a 503 that is not the auth-off answer (database busy) says try again, not 'nothing to sign out of'", async () => {
    mount((u, init) =>
      u.includes(LOGOUT_ALL) && init?.method === "POST"
        ? jsonResponse(503, { detail: "database busy" })
        : undefined,
    );
    const user = userEvent.setup();
    await openDialog(user);
    await user.click(screen.getByTestId("sign-out-everywhere-confirm"));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Nothing was changed");
    expect(alert).not.toHaveTextContent("Sign-in is off");
  });
});

describe("signOutEverywhereConsequence (W12)", () => {
  it.each([null, 0])("%s tokens: generic sentence, no digit", (n) => {
    const text = signOutEverywhereConsequence(n);
    expect(text).toContain("Any connected AI app tokens (MCP) you hold stop working");
    expect(text).not.toMatch(/\d/);
  });
  it("1 token: singular noun and verb", () => {
    expect(signOutEverywhereConsequence(1)).toContain("1 connected AI app token (MCP) stops working");
  });
  it("3 tokens: plural noun and verb", () => {
    expect(signOutEverywhereConsequence(3)).toContain("3 connected AI app tokens (MCP) stop working");
  });
  it.each([null, 0, 1, 3])("%s tokens: always names ntfy and this device", (n) => {
    const text = signOutEverywhereConsequence(n);
    expect(text).toContain("ntfy");
    expect(text).toContain("including this one");
  });
});
