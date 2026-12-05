// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — AuthProvider behaviour: refresh-on-mount, login flow,
// onAuthExpired wiring. Parent plan §"Phase 1 Pass 1.1 item 4".

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { AUTH_ERROR_LITERALS } from "../../src/api/auth";
import { ApiClient } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";
import {
  AuthProvider,
  RequireAuth,
  SIGN_IN_OFF_LOGIN_COPY,
  humaniseLoginError,
  useAuth,
  useUser,
} from "../../src/auth/AuthProvider";
import { SIGN_IN_DOC_URL } from "../../src/copy/docLinks";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function loginResponse(user = { id: "u1", email: "alice@home.lan", role: "user" as const }) {
  return jsonResponse(200, {
    access_token: "ax-1",
    token_type: "bearer",
    expires_in: 900,
    user,
  });
}

function MeProbe(): JSX.Element {
  const user = useUser();
  return (
    <div>
      <span data-testid="me">{user ? `${user.email}|${user.role}` : "anonymous"}</span>
    </div>
  );
}

/**
 * LUM-981: a failed boot refresh now asks `GET /api/v1/setup/status` through the bare global
 * `fetch` (like the login POST), so every test that boots without a session needs it answered.
 * `inner` handles every other global-fetch call.
 */
function withSetupStatus(
  inner: (input: RequestInfo, init?: RequestInit) => Response | Promise<Response>,
): typeof fetch {
  return (async (input: RequestInfo, init?: RequestInit) => {
    if (String(input).includes("/api/v1/setup/status")) return jsonResponse(200, { needs_setup: false });
    return inner(input, init);
  }) as unknown as typeof fetch;
}

let originalFetch: typeof fetch;
beforeEach(() => {
  originalFetch = globalThis.fetch;
  globalThis.fetch = withSetupStatus(() => jsonResponse(404, { detail: "unexpected" }));
});
afterEach(() => {
  globalThis.fetch = originalFetch;
  vi.restoreAllMocks();
});

describe("AuthProvider — refresh-on-mount", () => {
  it("renders the login form when refresh-on-mount returns 401", async () => {
    const tokens = new AccessTokenStore();
    const fetchImpl = vi.fn(async () => jsonResponse(401, { detail: "missing refresh cookie" }));
    const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });

    render(
      <AuthProvider client={client} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/email/i)).toBeInTheDocument();
      expect(screen.getByLabelText(/password/i)).toBeInTheDocument();
    });
  });

  it("renders children when refresh-on-mount succeeds and /me returns the user", async () => {
    const tokens = new AccessTokenStore();
    let call = 0;
    const fetchImpl = vi.fn(async (input: RequestInfo) => {
      call += 1;
      const url = String(input);
      if (url.includes("/auth/refresh")) return loginResponse();
      if (url.includes("/auth/me"))
        return jsonResponse(200, { id: "u1", email: "alice@home.lan", role: "user" });
      throw new Error(`unexpected fetch in refresh-on-mount test: ${url} (call ${call})`);
    });
    const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });

    render(
      <AuthProvider client={client} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("me").textContent).toBe("alice@home.lan|user");
    });
    expect(tokens.get()).toBe("ax-1");
  });
});

describe("AuthProvider — login flow", () => {
  it("submits POST /api/v1/auth/login and flips to authenticated on 200", async () => {
    const tokens = new AccessTokenStore();
    const refreshFetchImpl = vi.fn(async () =>
      jsonResponse(401, { detail: "missing refresh cookie" }),
    );
    const client = new ApiClient({
      tokens,
      fetchImpl: refreshFetchImpl as unknown as typeof fetch,
    });

    // The login form uses bare `fetch()` (not the apiClient) so we mock the
    // global. The window-level fetch covers BOTH the login POST and the
    // global usage paths inside the form.
    const loginGlobal = vi.fn(async (_input: RequestInfo, init?: RequestInit) => {
      expect(init?.method).toBe("POST");
      return loginResponse();
    });
    globalThis.fetch = withSetupStatus(loginGlobal);

    render(
      <AuthProvider client={client} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );

    await waitFor(() => screen.getByLabelText(/email/i));

    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/email/i), "alice@home.lan");
    await user.type(screen.getByLabelText(/password/i), "correct-horse-battery");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    await waitFor(() => {
      expect(screen.getByTestId("me").textContent).toBe("alice@home.lan|user");
    });
    expect(tokens.get()).toBe("ax-1");
  });

  it("renders inline error and stays on login form when login returns 401 invalid credentials", async () => {
    const tokens = new AccessTokenStore();
    const refreshFetchImpl = vi.fn(async () =>
      jsonResponse(401, { detail: "missing refresh cookie" }),
    );
    const client = new ApiClient({
      tokens,
      fetchImpl: refreshFetchImpl as unknown as typeof fetch,
    });

    const loginGlobal = vi.fn(async () => jsonResponse(401, { detail: "invalid credentials" }));
    globalThis.fetch = withSetupStatus(loginGlobal);

    render(
      <AuthProvider client={client} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );

    await waitFor(() => screen.getByLabelText(/email/i));

    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/email/i), "alice@home.lan");
    await user.type(screen.getByLabelText(/password/i), "definitely-wrong-pass");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(/email or password is incorrect/i);
    });
    expect(tokens.get()).toBeNull();
  });
});

describe("AuthProvider — adoptSession", () => {
  it("sets token, seeds ME cache, and advances gate for authenticated shell", async () => {
    const tokens = new AccessTokenStore();
    const fetchImpl = vi.fn(async (input: RequestInfo) => {
      const url = String(input);
      if (url.includes("/auth/me")) {
        return jsonResponse(200, { id: "u2", email: "invited@example.com", role: "user" });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });
    const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });

    function AdoptProbe(): JSX.Element {
      const { adoptSession } = useAuth();
      return (
        <button
          type="button"
          onClick={() =>
            adoptSession({
              access_token: "invite-access",
              token_type: "bearer",
              expires_in: 900,
              user: { id: "u2", email: "invited@example.com", role: "user" },
            })
          }
        >
          adopt
        </button>
      );
    }

    render(
      <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
        <AdoptProbe />
        <MeProbe />
      </AuthProvider>,
    );

    await userEvent.setup().click(screen.getByRole("button", { name: "adopt" }));
    await waitFor(() => {
      expect(screen.getByTestId("me").textContent).toBe("invited@example.com|user");
    });
    expect(tokens.get()).toBe("invite-access");
  });
});

describe("AuthProvider — onAuthExpired wiring", () => {
  it("flips back to anonymous when ApiClient signals onAuthExpired", async () => {
    const tokens = new AccessTokenStore();
    let call = 0;
    const fetchImpl = vi.fn(async (input: RequestInfo) => {
      call += 1;
      const url = String(input);
      if (url.includes("/auth/refresh")) return loginResponse(); // mount succeeds
      if (url.includes("/auth/me"))
        return jsonResponse(200, { id: "u1", email: "alice@home.lan", role: "user" });
      throw new Error(`unexpected fetch ${url} call ${call}`);
    });
    const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });

    render(
      <AuthProvider client={client} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("me").textContent).toBe("alice@home.lan|user");
    });

    // Simulate a hard 401 elsewhere in the app: client clears + onAuthExpired
    // fires, AuthProvider must flip to anonymous and re-render the login form.
    let exhaustedRefresh = false;
    fetchImpl.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/v1/audit") && !exhaustedRefresh) return jsonResponse(401, {});
      if (url.includes("/auth/refresh")) {
        exhaustedRefresh = true;
        return jsonResponse(401, { detail: "missing refresh cookie" });
      }
      return jsonResponse(401, {});
    });
    await client.fetch("/api/v1/audit");

    await waitFor(() => {
      expect(screen.getByLabelText(/email/i)).toBeInTheDocument();
    });
    expect(tokens.get()).toBeNull();
  });
});

describe("LoginForm — sign-in turned off", () => {
  it("C5 auth-off login 503 says so and links to About sign-in", async () => {
    const tokens = new AccessTokenStore();
    // Boot found no session and no setup to do (refresh 401, setup status false).
    const fetchImpl = vi.fn(async () => jsonResponse(401, { detail: "x" }));
    const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
    let loginAnswer = () =>
      jsonResponse(503, { detail: AUTH_ERROR_LITERALS.LOGIN_DISABLED_DEV_MODE });
    globalThis.fetch = withSetupStatus(() => loginAnswer());

    render(
      <AuthProvider client={client} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );
    await waitFor(() => screen.getByLabelText(/email/i));
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/email/i), "a@home.lan");
    await user.type(screen.getByLabelText(/password/i), "correct-horse-battery");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe(SIGN_IN_OFF_LOGIN_COPY);
    expect(alert.textContent).toContain("AUTH_ENABLED=true");
    expect(screen.getByRole("link", { name: "About sign-in" }).getAttribute("href")).toBe(SIGN_IN_DOC_URL);

    loginAnswer = () => jsonResponse(401, { detail: "invalid credentials" });
    await user.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Email or password is incorrect."));
    expect(screen.queryByRole("link", { name: "About sign-in" })).toBeNull();
  });

  it("C5b humaniseLoginError maps the auth-off 503 to the new copy", () => {
    expect(humaniseLoginError(503, AUTH_ERROR_LITERALS.LOGIN_DISABLED_DEV_MODE)).toBe(SIGN_IN_OFF_LOGIN_COPY);
  });

  it("humaniseLoginError never echoes server text for an unknown failure", () => {
    expect(humaniseLoginError(500, "Traceback: psycopg2 exploded")).toBe(
      "Lumogis couldn't sign you in. Something went wrong on Lumogis's side. Try again.",
    );
    expect(humaniseLoginError(0, "")).toBe(
      "Lumogis couldn't sign you in. Check your connection and try again.",
    );
  });
});
