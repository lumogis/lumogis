// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { MePrivacyModeView } from "../../../src/features/me/MePrivacyModeView";
import { LOCAL_ONLY_SENTENCE, PRIVACY_NOT_COVERED } from "../../../src/features/admin/privacyWords";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

describe("MePrivacyModeView", () => {
  let originalFetch: typeof fetch;

  beforeEach(() => {
    seedSignedInDevice("u1");
    originalFetch = globalThis.fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  let viewerRole: "user" | "admin" = "user";

  type Level = "local_only" | "allow_lookups" | "allow_cleaned" | "allow_cloud";
  // The cleaned level is a choice only where Core says so (`cleaned` below).
  const RANK: Record<Level, number> = { local_only: 0, allow_lookups: 1, allow_cleaned: 2, allow_cloud: 3 };

  function mount(
    policy: { mode: Level; own?: "inherit" | Level; cleaned?: boolean },
    onPatch?: (b: unknown) => void,
    patchStatus = 200,
  ) {
    const own = policy.own ?? "inherit";
    const effective: Level = own === "inherit" || RANK[own] > RANK[policy.mode] ? policy.mode : own;
    const fetchImpl = vi.fn(async (input, init) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, { id: "u1", role: viewerRole });
      if (u.includes("/api/v1/me/privacy-mode") && init?.method === "PATCH") {
        onPatch?.(JSON.parse(String(init.body)));
        return patchStatus === 200 ? jsonResponse(200, {}) : jsonResponse(patchStatus, { detail: "not allowed" });
      }
      if (u.includes("/api/v1/me/privacy-mode")) {
        return jsonResponse(200, {
          instance: { privacy_mode: policy.mode, privacy_effective: policy.mode },
          user_restriction: own,
          privacy_effective: effective,
          choices: (Object.keys(RANK) as Level[]).filter(
            (l) => RANK[l] <= RANK[policy.mode] && (l !== "allow_cleaned" || policy.cleaned === true),
          ),
        });
      }
      return jsonResponse(404, {});
    }) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;
    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl });
    render(
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <MePrivacyModeView />
      </AuthProvider>,
    );
  }

  it("at Local only shows the sentence and nothing to choose", async () => {
    mount({ mode: "local_only" });
    expect(await screen.findByText(LOCAL_ONLY_SENTENCE)).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    expect(screen.getByText(PRIVACY_NOT_COVERED)).toBeInTheDocument();
  });

  it("at the middle level offers two levels, never Online AI allowed", async () => {
    mount({ mode: "allow_lookups" });
    const group = await screen.findByRole("radiogroup", { name: "Your privacy level" });
    expect(within(group).getAllByRole("radio")).toHaveLength(2);
    expect(within(group).getByRole("radio", { name: /^Local AI \+ online lookups/ })).toBeChecked();
    expect(within(group).queryByRole("radio", { name: /^Online AI allowed/ })).not.toBeInTheDocument();
  });

  it("at Online AI allowed offers three levels, the selected one being the member's own", async () => {
    mount({ mode: "allow_cloud", own: "allow_lookups" });
    const group = await screen.findByRole("radiogroup", { name: "Your privacy level" });
    expect(within(group).getAllByRole("radio")).toHaveLength(3);
    expect(within(group).getByRole("radio", { name: /^Local AI \+ online lookups/ })).toBeChecked();
  });

  it.each([
    ["Online AI allowed", "inherit", "allow_lookups"],
    ["Local AI + online lookups", "allow_lookups", "allow_cloud"],
    ["Local only", "local_only", "allow_cloud"],
  ])("choosing %s patches %s", async (label, sent, startAt) => {
    const seen: unknown[] = [];
    mount({ mode: "allow_cloud", own: startAt === "allow_cloud" ? "inherit" : (startAt as Level) }, (b) => seen.push(b));
    const group = await screen.findByRole("radiogroup", { name: "Your privacy level" });
    await userEvent.click(within(group).getByRole("radio", { name: new RegExp(`^${label.replace("+", "\\+")}`) }));
    await waitFor(() => expect(seen).toEqual([{ user_restriction: sent }]));
  });

  it("stores Online AI, cleaned as an own choice (LUM-1125)", async () => {
    const seen: unknown[] = [];
    mount({ mode: "allow_cloud", cleaned: true }, (b) => seen.push(b));
    const group = await screen.findByRole("radiogroup", { name: "Your privacy level" });
    expect(within(group).getAllByRole("radio")).toHaveLength(4);
    await userEvent.click(within(group).getByRole("radio", { name: /^Online AI, cleaned/ }));
    await waitFor(() => expect(seen).toEqual([{ user_restriction: "allow_cleaned" }]));
  });

  it("names a cleaned household level and marks it as the member's", async () => {
    mount({ mode: "allow_cleaned", cleaned: true });
    const group = await screen.findByRole("radiogroup", { name: "Your privacy level" });
    expect(within(group).getAllByRole("radio")).toHaveLength(3);
    expect(within(group).getByRole("radio", { name: /^Online AI, cleaned/ })).toBeChecked();
  });

  it("shows an admin the raw details under the sentence", async () => {
    viewerRole = "admin";
    try {
      mount({ mode: "allow_cloud" }, undefined, 403);
      await userEvent.click(await screen.findByRole("radio", { name: /^Local only/ }));
      const details = await screen.findByTestId("error-details");
      await userEvent.click(within(details).getByText("Details for whoever looks after Lumogis"));
      expect(details).toHaveTextContent("HTTP 403");
      expect(details).toHaveTextContent("not allowed");
    } finally {
      viewerRole = "user";
    }
  });

  it("shows a failed change inline", async () => {
    mount({ mode: "allow_cloud" }, undefined, 403);
    await userEvent.click(await screen.findByRole("radio", { name: /^Local only/ }));
    expect(
      await screen.findByText("Lumogis couldn't save your privacy setting. You don't have permission to do that."),
    ).toBeInTheDocument();
    expect(screen.queryByText("not allowed")).not.toBeInTheDocument();
    expect(screen.queryByTestId("error-details")).not.toBeInTheDocument();
  });

  it("offers a retry when loading fails", async () => {
    const fetchImpl = vi.fn(async (input) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, { id: "u1", role: viewerRole });
      return jsonResponse(500, { detail: "boom" });
    }) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;
    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl });
    render(
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <MePrivacyModeView />
      </AuthProvider>,
    );
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});
