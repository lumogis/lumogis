// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — Settings → Phone app, with the REAL address hook and a fake server: the one-time
// look-up of the computer's address (R7/R12) and the tour handoff's arrival focus.

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { INSTALL_COPY } from "../../../src/copy/install";
import { PhoneAppView } from "../../../src/features/install/PhoneAppView";
import { SettingsHeadingContext } from "../../../src/features/settings/settingsHeading";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const ADMIN = { id: "u1", email: "a@home.lan", role: "admin" as const };
const MEMBER = { id: "u2", email: "m@home.lan", role: "user" as const };

function server(
  user: typeof ADMIN | typeof MEMBER,
  adminStatus: Record<string, unknown>,
  opts: { foundByDetect?: string; slowReadAfterDetectMs?: number } = {},
) {
  const calls: string[] = [];
  let detected = false;
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "http://localhost").pathname;
    calls.push(`${init?.method ?? "GET"} ${path}`);
    if (path === "/api/v1/auth/me") return jsonResponse(200, user);
    if (path === "/api/v1/secure-address") return jsonResponse(200, { url: null });
    if (path === "/api/v1/admin/secure-address") {
      if (detected && opts.slowReadAfterDetectMs) await new Promise((r) => setTimeout(r, opts.slowReadAfterDetectMs));
      return jsonResponse(200, detected && opts.foundByDetect ? { ...adminStatus, suggested_address: opts.foundByDetect } : adminStatus);
    }
    if (path === "/api/v1/admin/secure-address/detect") {
      detected = true;
      return jsonResponse(200, adminStatus);
    }
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
  return { fetchImpl, calls };
}

const NULL_STATUS = { lan_address: null, suggested_address: null, detection_unavailable_reason: null };
const detects = (calls: string[]) => calls.filter((c) => c === "POST /api/v1/admin/secure-address/detect").length;

function FrameHeading({ children }: { children: ReactNode }): JSX.Element {
  const ref = useRef<HTMLHeadingElement>(null);
  return (
    <SettingsHeadingContext.Provider value={ref}>
      <h1 ref={ref} tabIndex={-1}>
        Phone app
      </h1>
      {children}
    </SettingsHeadingContext.Provider>
  );
}

function mount(s: ReturnType<typeof server>, state?: object) {
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: s.fetchImpl });
  return render(
    <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
      <MemoryRouter initialEntries={[{ pathname: "/settings/phone", state }]}>
        <FrameHeading>
          <PhoneAppView />
        </FrameHeading>
      </MemoryRouter>
    </AuthProvider>,
  );
}

describe("PhoneAppView with the real address hook", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    seedSignedInDevice("u1");
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("an admin on localhost with no known address: Core is asked once, across the refetch and the disclosure", async () => {
    const s = server(ADMIN, NULL_STATUS);
    mount(s);
    await waitFor(() => expect(detects(s.calls)).toBe(1));
    // Let the refetch after the detect settle, then try to provoke a second detect.
    await screen.findByText(/couldn't find this computer's address/);
    await new Promise((r) => setTimeout(r, 50));
    expect(detects(s.calls)).toBe(1);
    expect(screen.getByRole("textbox", { name: INSTALL_COPY.formLabel })).toBeInTheDocument();

    await userEvent.setup().click(screen.getByRole("button", { name: "Look again" }));
    await waitFor(() => expect(detects(s.calls)).toBe(2));
  });

  it("a successful look-up never flashes the 'couldn't find it' message while the re-resolve is in flight", async () => {
    const s = server(ADMIN, NULL_STATUS, { foundByDetect: "192.168.1.77", slowReadAfterDetectMs: 150 });
    mount(s);
    let flashed = false;
    const until = Date.now() + 1500;
    while (Date.now() < until && !screen.queryByRole("img", { name: /QR code for http:\/\/192\.168\.1\.77/ })) {
      if (screen.queryByText(/couldn't find this computer's address/)) flashed = true;
      await new Promise((r) => setTimeout(r, 5));
    }
    expect(screen.queryByRole("img", { name: /192\.168\.1\.77/ })).not.toBeNull();
    expect(flashed).toBe(false);
  });

  it("saving then forgetting an address does not ask Core a second time (the once-flag outlives a re-resolve)", async () => {
    const user = userEvent.setup();
    const s = server(ADMIN, NULL_STATUS);
    mount(s);
    await waitFor(() => expect(detects(s.calls)).toBe(1));
    await screen.findByText(/couldn't find this computer's address/);

    await user.type(screen.getByRole("textbox", { name: INSTALL_COPY.formLabel }), "192.168.1.60");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("img", { name: "QR code for http://192.168.1.60" });
    await user.click(screen.getByRole("button", { name: "Use a different address" }));
    await user.click(screen.getByRole("button", { name: "Forget this address" }));
    await screen.findByRole("textbox", { name: INSTALL_COPY.formLabel });
    await new Promise((r) => setTimeout(r, 100));
    expect(detects(s.calls)).toBe(1);
  });

  it("Core says detection cannot work here: no detect at all, and no Look again", async () => {
    const s = server(ADMIN, { ...NULL_STATUS, detection_unavailable_reason: "docker_desktop" });
    mount(s);
    await screen.findByRole("textbox", { name: INSTALL_COPY.formLabel });
    await new Promise((r) => setTimeout(r, 50));
    expect(detects(s.calls)).toBe(0);
    expect(screen.queryByRole("button", { name: "Look again" })).toBeNull();
  });

  it("a member never asks the admin routes", async () => {
    seedSignedInDevice("u2");
    const s = server(MEMBER, NULL_STATUS);
    mount(s);
    await screen.findByRole("textbox", { name: INSTALL_COPY.formLabel });
    await new Promise((r) => setTimeout(r, 50));
    expect(s.calls.some((c) => c.includes("/admin/"))).toBe(false);
  });

  it("an address that is found becomes a code", async () => {
    const s = server(ADMIN, { ...NULL_STATUS, suggested_address: "192.168.1.20" });
    mount(s);
    expect(await screen.findByRole("img", { name: /QR code for http:\/\/192\.168\.1\.20/ })).toBeInTheDocument();
    expect(detects(s.calls)).toBe(0);
  });

  it("arriving from the tour's handoff puts focus on the page title; an ordinary visit does not", async () => {
    const s = server(ADMIN, { ...NULL_STATUS, suggested_address: "192.168.1.20" });
    const { unmount } = mount(s, { fromOnboarding: true });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Phone app" })));
    unmount();
    mount(server(ADMIN, NULL_STATUS));
    await screen.findByRole("textbox", { name: INSTALL_COPY.formLabel });
    expect(document.activeElement).not.toBe(screen.getByRole("heading", { name: "Phone app" }));
  });
});
