// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { INVITE_ONBOARDING_STORAGE_KEY } from "../../../src/api/invites";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { InviteRedemptionPage } from "../../../src/features/invite/InviteRedemptionPage";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("InviteRedemptionPage", () => {
  let originalFetch: typeof fetch;
  const tokens = new AccessTokenStore();

  beforeEach(() => {
    originalFetch = globalThis.fetch;
    tokens.clear();
    sessionStorage.clear();
    window.history.replaceState({}, "", "/");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
    sessionStorage.clear();
  });

  function renderPage(token = "linv_abcdefghijklmnopqrstuvwxyz123456789"): void {
    // The page strips the real address bar, which MemoryRouter does not touch.
    window.history.replaceState({}, "", `/invite?token=${encodeURIComponent(token)}`);
    render(
      <MemoryRouter initialEntries={[`/invite?token=${encodeURIComponent(token)}`]}>
        <Routes>
          <Route
            path="/invite"
            element={
              <AuthProvider tokens={tokens} skipRefreshOnMount>
                <InviteRedemptionPage />
              </AuthProvider>
            }
          />
          <Route path="/chat" element={<div>Chat home</div>} />
        </Routes>
      </MemoryRouter>,
    );
  }

  it("happy path stores onboarding hint and access token after redeem", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/redeem") && init?.method === "POST") {
        return jsonResponse(200, {
          access_token: "invite-tok",
          token_type: "bearer",
          expires_in: 900,
          user: { id: "u1", email: "new@example.com", role: "user" },
          invite_onboarding: { allows_shared: true },
        });
      }
      if (url.includes("/invites/") && !url.includes("/redeem")) {
        return jsonResponse(200, {
          allows_shared: true,
          expires_at: new Date(Date.now() + 3600_000).toISOString(),
        });
      }
      if (url.includes("/auth/me")) {
        return jsonResponse(200, { id: "u1", email: "new@example.com", role: "user" });
      }
      return jsonResponse(404, { detail: "not found" });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    renderPage();

    await waitFor(() => {
      expect(screen.getByLabelText(/email/i)).toBeInTheDocument();
    });
    expect(window.location.pathname).toBe("/invite");
    expect(window.location.search).toBe("");

    await user.type(screen.getByLabelText(/email/i), "new@example.com");
    await user.type(screen.getByLabelText(/password/i), "securepass1234");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => {
      expect(tokens.get()).toBe("invite-tok");
    });
    const stored = sessionStorage.getItem(INVITE_ONBOARDING_STORAGE_KEY);
    expect(stored).toContain("allows_shared");
    await waitFor(() => {
      expect(screen.getByText("Chat home")).toBeInTheDocument();
    });
  });

  it("shows error for invalid token peek", async () => {
    globalThis.fetch = vi.fn(async () =>
      jsonResponse(404, { detail: "Invite link is invalid or expired" }),
    ) as unknown as typeof fetch;
    renderPage("linv_bad");
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(/invalid or expired/i);
    });
  });

  it("WEB-006: the token leaves the address before the check answers, and stays out when it fails", async () => {
    let answer: (r: Response) => void = () => undefined;
    const peeked: string[] = [];
    globalThis.fetch = vi.fn((input: RequestInfo) => {
      if (!String(input).includes("/invites/")) return Promise.resolve(jsonResponse(401, {}));
      peeked.push(String(input));
      return new Promise<Response>((resolve) => (answer = resolve));
    }) as unknown as typeof fetch;
    renderPage("linv_dead");

    await waitFor(() => expect(peeked).toHaveLength(1));
    expect(peeked[0]).toContain("linv_dead");
    expect(window.location.href).not.toContain("linv_dead");
    expect(window.location.pathname).toBe("/invite");

    answer(jsonResponse(404, { detail: "Invite link is invalid or expired" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/invalid or expired/i);
    expect(window.location.search).toBe("");
    // A dead invite stays dead: no retry.
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("offers Try again with the same token when the check never reached Lumogis", async () => {
    const peeked: string[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo) => {
      if (!String(input).includes("/invites/")) return jsonResponse(401, {});
      peeked.push(String(input));
      if (peeked.length === 1) throw new TypeError("Failed to fetch");
      return jsonResponse(200, { allows_shared: false });
    }) as unknown as typeof fetch;
    renderPage("linv_good");

    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("Email")).toBeInTheDocument();
    expect(peeked).toHaveLength(2);
    expect(peeked[1]).toContain("linv_good");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows a plain sentence, never the server text, when redeeming fails", async () => {
    const user = userEvent.setup();
    globalThis.fetch = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
      if (String(input).includes("/redeem") && init?.method === "POST") {
        return jsonResponse(409, { detail: "email already registered (db row 7)" });
      }
      return jsonResponse(200, { allows_shared: true });
    }) as unknown as typeof fetch;
    render(
      <MemoryRouter initialEntries={["/invite?token=linv_abcdefghijklmnopqrstuvwxyz123456789"]}>
        <AuthProvider tokens={tokens} skipRefreshOnMount>
          <InviteRedemptionPage />
        </AuthProvider>
      </MemoryRouter>,
    );
    await user.type(await screen.findByLabelText("Email"), "new@example.com");
    await user.type(screen.getByLabelText(/^Password/), "a-long-password-1");
    await user.click(screen.getByRole("button", { name: /create account/i }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Lumogis couldn't create your account.");
    expect(alert).not.toHaveTextContent("db row 7");
    // AuthProvider supplies the viewer role itself (a signed-out visitor is not an admin).
    expect(screen.queryByTestId("error-details")).toBeNull();
  });
});
