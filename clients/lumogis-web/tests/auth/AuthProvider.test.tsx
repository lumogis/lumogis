// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — AuthProvider behaviour: refresh-on-mount, login flow,
// onAuthExpired wiring. Parent plan §"Phase 1 Pass 1.1 item 4".

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { AUTH_ERROR_LITERALS } from "../../src/api/auth";
import { ApiClient } from "../../src/api/client";
import { clearPendingSignOut, isSignOutPending } from "../../src/api/pendingSignOut";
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
import { SpeakerRequestPage } from "../../src/features/speaker/SpeakerRequestPage";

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

describe("AuthProvider — a sign-in that cannot finish (LUM-1191)", () => {
  const FAILED = "Lumogis couldn't sign you in. Check your connection and try again.";

  async function signIn(login: (init?: RequestInit) => Promise<Response>) {
    const tokens = new AccessTokenStore();
    const client = new ApiClient({
      tokens,
      fetchImpl: vi.fn(async () => jsonResponse(401, { detail: "missing refresh cookie" })) as unknown as typeof fetch,
    });
    let attempts = 0;
    globalThis.fetch = withSetupStatus(
      vi.fn(async (_input: RequestInfo, init?: RequestInit) => (++attempts === 1 ? login(init) : loginResponse())),
    );
    render(
      <AuthProvider client={client} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );
    await waitFor(() => screen.getByLabelText(/email/i));
    const user = userEvent.setup({
      advanceTimers: (ms) => (vi.isFakeTimers() ? vi.advanceTimersByTime(ms) : undefined),
    });
    await user.type(screen.getByLabelText(/email/i), "alice@home.lan");
    await user.type(screen.getByLabelText(/password/i), "correct-horse-battery");
    await user.click(screen.getByRole("button", { name: /sign in/i }));
    return { user, tokens };
  }

  async function expectUsableFormThatCanSignIn(user: ReturnType<typeof userEvent.setup>, tokens: AccessTokenStore) {
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(FAILED));
    expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    expect(screen.getByLabelText(/password/i)).toBeEnabled();
    expect(tokens.get()).toBeNull();
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(screen.getByTestId("me").textContent).toBe("alice@home.lan|user"));
  }

  beforeEach(() => clearPendingSignOut());
  afterEach(() => vi.useRealTimers());

  it("a lost connection says so and leaves the form usable", async () => {
    const { user, tokens } = await signIn(async () => {
      throw new TypeError("Failed to fetch");
    });
    await expectUsableFormThatCanSignIn(user, tokens);
  });

  it("an answer whose body cannot be read does the same", async () => {
    const { user, tokens } = await signIn(async () => new Response("<html>", { status: 200 }));
    await expectUsableFormThatCanSignIn(user, tokens);
  });

  // Core said yes, so the cookie may be set although the page says it failed.
  it("an unreadable yes marks a sign-out as pending, and the next good sign-in drops the mark", async () => {
    const { user, tokens } = await signIn(async () => new Response("<html>", { status: 200 }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(FAILED));
    expect(isSignOutPending()).toBe(true);
    await expectUsableFormThatCanSignIn(user, tokens);
    expect(isSignOutPending()).toBe(false);
  });

  it("a sign-in Core never answered marks nothing", async () => {
    await signIn(async () => {
      throw new TypeError("Failed to fetch");
    });
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(FAILED));
    expect(isSignOutPending()).toBe(false);
  });

  it("no answer for 30 seconds does the same", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { user, tokens } = await signIn(
      (init) =>
        new Promise<Response>((_, reject) =>
          init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
        ),
    );
    await act(() => vi.advanceTimersByTimeAsync(29_000));
    expect(screen.queryByRole("alert")).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    await expectUsableFormThatCanSignIn(user, tokens);
  });
});

describe("AuthProvider — a speaker request opened while signed out", () => {
  it("asks for sign-in, then shows the request at the same address", async () => {
    const id = "3f2b8c1e-9a4d-4e7b-8f10-2c6d5a9b1e04";
    const tokens = new AccessTokenStore();
    const fetchImpl = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/auth/refresh")) return jsonResponse(401, { detail: "missing refresh cookie" });
      if (url.includes("/auth/me"))
        return jsonResponse(200, { id: "u1", email: "alice@home.lan", role: "user" });
      if (url.includes(`/speaker-requests/${id}`))
        return jsonResponse(200, {
          id,
          kind: "action",
          state: "done",
          action_words: null,
          utterance: null,
          reason: null,
          speaker_label: "Kitchen",
          created_at: "2026-12-22T10:00:00Z",
          expires_at: "2026-12-23T10:00:00Z",
        });
      return jsonResponse(404, { detail: "unexpected" });
    });
    const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
    globalThis.fetch = withSetupStatus(() => loginResponse());

    function Where(): JSX.Element {
      return <span data-testid="where">{useLocation().pathname}</span>;
    }

    render(
      <MemoryRouter initialEntries={[`/speaker/${id}`]}>
        <AuthProvider client={client} tokens={tokens}>
          <RequireAuth>
            <Where />
            <Routes>
              <Route path="/speaker/:requestId" element={<SpeakerRequestPage />} />
              <Route path="/chat" element={null} />
            </Routes>
          </RequireAuth>
        </AuthProvider>
      </MemoryRouter>,
    );

    const user = userEvent.setup();
    await user.type(await screen.findByLabelText(/email/i), "alice@home.lan");
    await user.type(screen.getByLabelText(/password/i), "correct-horse-battery");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    expect(await screen.findByTestId("speaker-request")).toHaveAttribute("data-state", "done");
    expect(screen.getByTestId("where")).toHaveTextContent(`/speaker/${id}`);

    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByTestId("where")).toHaveTextContent("/chat");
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

describe("AuthProvider — an outage is not a sign-out (LUM-955)", () => {
  const alice = { id: "u1", email: "alice@home.lan", role: "user" };
  const outage = () => jsonResponse(503, { error: "auth check unavailable" });

  function renderApp(answers: { refresh: () => Response; me: () => Response }) {
    const tokens = new AccessTokenStore();
    const fetchImpl = vi.fn(async (input: RequestInfo) =>
      String(input).includes("/auth/refresh") ? answers.refresh() : answers.me(),
    );
    const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
    render(
      <AuthProvider client={client} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );
    const meCalls = () => fetchImpl.mock.calls.filter(([u]) => String(u).includes("/auth/me")).length;
    return { meCalls };
  }

  const refocus = () => window.dispatchEvent(new Event("visibilitychange"));
  const signedIn = () => expect(screen.getByTestId("me").textContent).toBe("alice@home.lan|user");

  it("keeps the member signed in when /auth/me fails on focus, and signs out on a 401", async () => {
    const answers = { refresh: () => loginResponse(), me: () => jsonResponse(200, alice) };
    const { meCalls } = renderApp(answers);
    await waitFor(signedIn);

    answers.me = outage;
    const before = meCalls();
    refocus();
    await waitFor(() => expect(meCalls()).toBeGreaterThan(before));
    await new Promise((r) => setTimeout(r, 50));
    signedIn();

    answers.me = () => jsonResponse(401, { error: "invalid token" });
    answers.refresh = () => jsonResponse(401, { detail: "invalid refresh token" });
    refocus();
    await waitFor(() => expect(screen.getByLabelText(/password/i)).toBeInTheDocument());
  });

  it.each([
    ["the refresh", { refresh: () => jsonResponse(500, { detail: "x" }), me: outage }],
    ["/auth/me", { refresh: () => loginResponse(), me: outage }],
  ])("a page opened while %s fails waits and then signs in", async (_name, down) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const answers: { refresh: () => Response; me: () => Response } = { ...down };
      const { meCalls } = renderApp(answers);
      await vi.advanceTimersByTimeAsync(6_000);
      expect(screen.queryByLabelText(/password/i)).toBeNull();
      expect(meCalls()).toBeLessThan(5); // it polls, it does not spin

      answers.refresh = () => loginResponse();
      answers.me = () => jsonResponse(200, alice);
      await vi.advanceTimersByTimeAsync(6_000);
      await waitFor(signedIn);
    } finally {
      vi.useRealTimers();
    }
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

describe("LoginForm — Keep me signed in (LUM-1215)", () => {
  const HINT = /This sign-in ends when you close the browser, or after 24 hours with Lumogis closed\./;

  async function renderForm() {
    const sent: unknown[] = [];
    globalThis.fetch = withSetupStatus((_url, init) => {
      sent.push(JSON.parse(String(init?.body)));
      return jsonResponse(401, { detail: "invalid credentials" });
    });
    const tokens = new AccessTokenStore();
    const fetchImpl = (async () => jsonResponse(401, {})) as typeof fetch;
    render(
      <AuthProvider client={new ApiClient({ tokens, fetchImpl })} tokens={tokens}>
        <RequireAuth>
          <MeProbe />
        </RequireAuth>
      </AuthProvider>,
    );
    const box = await screen.findByRole("checkbox", { name: "Keep me signed in" });
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/email/i), "alice@home.lan");
    await user.type(screen.getByLabelText(/password/i), "correct-horse-battery");
    const submit = async () => {
      const before = sent.length;
      await user.click(screen.getByRole("button", { name: /sign in/i }));
      await waitFor(() => expect(sent.length).toBe(before + 1));
      await waitFor(() => expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled());
      return sent[before] as { keep_signed_in?: boolean };
    };
    return { box, user, submit };
  }

  it("16 is ticked at first; the label and the keyboard change what is sent", async () => {
    const { box, user, submit } = await renderForm();
    expect(box).toBeChecked();
    expect(screen.queryByText(HINT)).toBeNull();
    expect((await submit()).keep_signed_in).toBe(true);

    await user.click(screen.getByText("Keep me signed in"));
    expect(box).not.toBeChecked();
    expect(box).toHaveAccessibleDescription(HINT);
    expect((await submit()).keep_signed_in).toBe(false);

    box.focus();
    await user.keyboard(" ");
    expect(box).toBeChecked();
    expect(screen.queryByText(HINT)).toBeNull();
  });

  it("17 keeps the autocomplete values password managers use", async () => {
    await renderForm();
    expect(screen.getByLabelText("Email")).toHaveAttribute("autocomplete", "username");
    expect(screen.getByLabelText("Password")).toHaveAttribute("autocomplete", "current-password");
  });
});
