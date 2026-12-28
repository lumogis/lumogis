// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1080: the shared update-status query and its pure helpers. Admins ask once
// (shared by the shell corner, the phone dot and the Health card); members never
// ask; a demoted admin's cached answer is not handed back; a failed request is
// not retried.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";
import { jsonResponse } from "../helpers/jsonResponse";

const auth: { user: { id: string; email: string; role: "admin" | "user" } | null; client: ApiClient | null } = {
  user: null,
  client: null,
};
vi.mock("../../src/auth/AuthProvider", () => ({
  useUser: () => auth.user,
  useAuth: () => ({ client: auth.client }),
}));

import {
  ADMIN_UPDATE_STATUS_QUERY_KEY,
  displayVersion,
  hasUpdate,
  safeReleaseUrl,
  useAdminUpdateStatus,
  type UpdateStatusResponse,
} from "../../src/api/adminUpdateStatus";

const URL_PATH = "/api/v1/admin/diagnostics/update-status";

function payload(over: Partial<UpdateStatusResponse> = {}): UpdateStatusResponse {
  return {
    current_version: "0.17.0",
    latest_version: "v0.18.0",
    update_available: true,
    checked: true,
    checked_at: "2026-12-10T08:00:00Z",
    release_url: "https://github.com/lumogis/lumogis/releases/tag/v0.18.0",
    error: null,
    ...over,
  };
}

describe("displayVersion", () => {
  it("strips one leading v and surrounding space", () => {
    expect(displayVersion("0.17.0")).toBe("0.17.0");
    expect(displayVersion("v0.18.0")).toBe("0.18.0");
    expect(displayVersion(" V1.0.0 ")).toBe("1.0.0");
  });
});

describe("hasUpdate", () => {
  it("is true only when the server checked and found a newer release", () => {
    expect(hasUpdate(payload())).toBe(true);
    expect(hasUpdate(payload({ checked: false, update_available: true }))).toBe(false);
    expect(hasUpdate(payload({ update_available: false }))).toBe(false);
    expect(hasUpdate(undefined)).toBe(false);
  });
});

describe("safeReleaseUrl", () => {
  it("keeps https URLs and drops everything else", () => {
    const ok = "https://github.com/lumogis/lumogis/releases/tag/v0.18.0";
    expect(safeReleaseUrl(ok)).toBe(ok);
    for (const bad of [null, "", "not a url", "http://github.com/x", "javascript:alert(1)"]) {
      expect(safeReleaseUrl(bad)).toBeNull();
    }
  });
});

describe("useAdminUpdateStatus", () => {
  afterEach(() => {
    auth.user = null;
    auth.client = null;
  });

  function setup(role: "admin" | "user", respond: () => Response, seed?: UpdateStatusResponse) {
    const fetchImpl = vi.fn(async () => respond());
    auth.user = { id: "u1", email: "a@home.lan", role };
    auth.client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as unknown as typeof fetch });
    // No app defaults here: the hook itself must say "no retry".
    const queryClient = new QueryClient();
    if (seed) queryClient.setQueryData(ADMIN_UPDATE_STATUS_QUERY_KEY, seed);
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    const calls = () => fetchImpl.mock.calls.filter((c: unknown[]) => String(c[0]).includes(URL_PATH));
    return { wrapper, calls };
  }

  function Probe({ name }: { name: string }) {
    const s = useAdminUpdateStatus();
    return (
      <div data-testid={name}>
        {s.data ? `data:${s.data.current_version}` : "data:none"} {s.isError ? "error" : "ok"}
      </div>
    );
  }

  it("an admin asks once, even with two users of the hook in one tree", async () => {
    const { wrapper: Wrapper, calls } = setup("admin", () => jsonResponse(200, payload()));
    render(
      <Wrapper>
        <Probe name="a" />
        <Probe name="b" />
      </Wrapper>,
    );
    await waitFor(() => expect(screen.getByTestId("a").textContent).toContain("data:0.17.0"));
    expect(screen.getByTestId("b").textContent).toContain("data:0.17.0");
    expect(calls()).toHaveLength(1);
  });

  it("a member never asks and gets no data", async () => {
    const { wrapper: Wrapper, calls } = setup("user", () => jsonResponse(200, payload()));
    render(
      <Wrapper>
        <Probe name="a" />
      </Wrapper>,
    );
    // Give a (wrong) request the chance to go out before asserting there was none.
    await new Promise((r) => setTimeout(r, 20));
    expect(calls()).toHaveLength(0);
    expect(screen.getByTestId("a").textContent).toBe("data:none ok");
  });

  it("a demoted admin does not get the cached answer", async () => {
    const { wrapper: Wrapper, calls } = setup("user", () => jsonResponse(200, payload()), payload());
    render(
      <Wrapper>
        <Probe name="a" />
      </Wrapper>,
    );
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByTestId("a").textContent).toBe("data:none ok");
    expect(calls()).toHaveLength(0);
  });

  it("a 500 gives no data, an error flag and exactly one request (no retry)", async () => {
    const { wrapper: Wrapper, calls } = setup("admin", () => jsonResponse(500, { detail: "boom" }));
    render(
      <Wrapper>
        <Probe name="a" />
      </Wrapper>,
    );
    await waitFor(() => expect(screen.getByTestId("a").textContent).toBe("data:none error"));
    await new Promise((r) => setTimeout(r, 20));
    expect(calls()).toHaveLength(1);
  });
});
