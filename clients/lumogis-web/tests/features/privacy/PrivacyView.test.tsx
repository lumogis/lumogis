// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1092 — Settings → Privacy: the household level for admins, a member's own level for
// members, and the tour hand-off's arrival focus on the page title.

import { focusManager } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useRef, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { PRIVACY_NOT_COVERED, LOCAL_ONLY_SENTENCE } from "../../../src/features/admin/privacyWords";
import { ADMIN_TURN_ONLINE_AI_ON_PATH } from "../../../src/features/_shared/privacyBlockCopy";
import { PrivacyView } from "../../../src/features/privacy/PrivacyView";
import { SettingsHeadingContext } from "../../../src/features/settings/settingsHeading";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

type Level = "local_only" | "allow_lookups" | "allow_cloud";
const RANK: Record<Level, number> = { local_only: 0, allow_lookups: 1, allow_cloud: 2 };

function server(role: "admin" | "user", level: Level, settings: object = {}) {
  return vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path === "/api/v1/auth/me") return jsonResponse(200, { id: "u1", email: "u1@home.lan", role });
    if (path === "/settings") {
      return jsonResponse(200, { privacy_mode: level, privacy_effective: level, ...settings });
    }
    if (path === "/api/v1/me/privacy-mode") {
      return jsonResponse(200, {
        instance: { privacy_mode: level, privacy_effective: level },
        user_restriction: "inherit",
        privacy_effective: level,
        choices: (Object.keys(RANK) as Level[]).filter((l) => RANK[l] <= RANK[level]),
      });
    }
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
}

function FrameHeading({ children }: { children: ReactNode }): JSX.Element {
  const ref = useRef<HTMLHeadingElement>(null);
  return (
    <SettingsHeadingContext.Provider value={ref}>
      <h1 ref={ref} tabIndex={-1}>
        Privacy
      </h1>
      {children}
    </SettingsHeadingContext.Provider>
  );
}

function mount(fetchImpl: typeof fetch, state?: unknown, search = "") {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  globalThis.fetch = fetchImpl;
  render(
    <MemoryRouter initialEntries={[{ pathname: "/settings/privacy", search, state }]}>
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <FrameHeading>
          <PrivacyView />
        </FrameHeading>
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("health questions at the cleaned level (LUM-1127)", () => {
  function cleaned(role: "admin" | "user", level: string, saved: unknown[], fail = false) {
    let on = false;
    return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), "http://localhost").pathname;
      if (path === "/api/v1/auth/me") return jsonResponse(200, { id: "u1", email: "u1@home.lan", role });
      const choices = ["local_only", "allow_lookups", "allow_cleaned", "allow_cloud"];
      if (path === "/settings")
        return jsonResponse(200, { privacy_mode: level, privacy_effective: level, privacy_choices: choices });
      if (path === "/api/v1/hidden-names") return jsonResponse(200, { names: [] });
      if (path !== "/api/v1/me/privacy-mode") return jsonResponse(404, {});
      if (init?.method === "PATCH") {
        saved.push(JSON.parse(String(init.body)));
        if (fail) return jsonResponse(500, {});
        on = !on;
      }
      return jsonResponse(200, {
        instance: { privacy_mode: level, privacy_effective: level },
        user_restriction: "inherit",
        privacy_effective: level,
        choices,
        health_online: on,
      });
    }) as unknown as typeof fetch;
  }

  beforeEach(() => seedSignedInDevice("u1"));

  it.each(["admin", "user"] as const)("%s: off by default, and one tap saves only this choice", async (role) => {
    const saved: unknown[] = [];
    mount(cleaned(role, "allow_cleaned", saved));
    const toggle = await screen.findByRole("switch", { name: "Health questions may go online" });
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toBeChecked());
    expect(saved).toEqual([{ health_online: true }]);
  });

  it("a failed save says so and stays off", async () => {
    mount(cleaned("user", "allow_cleaned", [], true));
    const toggle = await screen.findByRole("switch", { name: "Health questions may go online" });
    fireEvent.click(toggle);
    expect(await screen.findByRole("alert")).toHaveTextContent(/save your privacy setting/i);
    expect(toggle).not.toBeChecked();
  });

  it.each(["allow_lookups", "allow_cloud"])("is not shown at %s, where it means nothing", async (level) => {
    mount(cleaned("user", level, []));
    await screen.findByRole("radiogroup", { name: "Your privacy level" });
    expect(screen.queryByRole("switch")).toBeNull();
  });
});

describe("names to hide before a question goes online (LUM-1128)", () => {
  const TITLE = "Names to hide before a question goes online";

  function names(level: string, sent: unknown[], answer: () => Response | null = () => null) {
    let stored = ["Annika, Anni"];
    return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), "http://localhost").pathname;
      if (path === "/api/v1/auth/me") return jsonResponse(200, { id: "u1", email: "u1@home.lan", role: "user" });
      if (path === "/api/v1/me/privacy-mode") {
        return jsonResponse(200, {
          instance: { privacy_mode: level, privacy_effective: level },
          user_restriction: "inherit",
          privacy_effective: level,
          choices: ["local_only", level],
        });
      }
      if (path !== "/api/v1/hidden-names") return jsonResponse(404, {});
      if (init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as { names: string[] };
        sent.push(body);
        const refused = answer();
        if (refused) return refused;
        stored = body.names.filter((n) => n.trim() !== "");
      }
      return jsonResponse(200, { names: stored });
    }) as unknown as typeof fetch;
  }

  beforeEach(() => seedSignedInDevice("u1"));
  afterEach(cleanup);

  it("shows the list, one person per line, and saves what was typed", async () => {
    const sent: unknown[] = [];
    mount(names("allow_cleaned", sent));
    const box = await screen.findByRole("textbox", { name: TITLE });
    expect(box).toHaveValue("Annika, Anni");
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    fireEvent.change(box, { target: { value: "Annika, Anni\nMia\n" } });
    fireEvent.click(save);
    await waitFor(() => expect(box).toHaveValue("Annika, Anni\nMia"));
    expect(sent).toEqual([{ names: ["Annika, Anni", "Mia", ""] }]);
    expect(save).toBeDisabled();
  });

  it("a refused save says why and keeps the text", async () => {
    const why = "Use at most 200 lines, each with at most 200 characters.";
    mount(names("allow_cleaned", [], () => jsonResponse(422, { detail: { message: why } })));
    const box = await screen.findByRole("textbox", { name: TITLE });
    fireEvent.change(box, { target: { value: "Mia" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(why);
    expect(box).toHaveValue("Mia");
  });

  it("keeps the box and the typed text when a reload in the background fails", async () => {
    const ok = names("allow_cleaned", []);
    let down = false;
    let failed = 0;
    mount(
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (down && String(input).includes("hidden-names")) {
          failed += 1;
          return jsonResponse(500, {});
        }
        return ok(input, init);
      }) as unknown as typeof fetch,
    );
    const box = await screen.findByRole("textbox", { name: TITLE });
    fireEvent.change(box, { target: { value: "Mia" } });
    down = true;
    // Coming back to the tab reloads the list.
    act(() => focusManager.setFocused(false));
    act(() => focusManager.setFocused(true));
    await waitFor(() => expect(failed).toBeGreaterThan(0));
    // Long enough for the failure to reach the card (no retry here).
    await act(() => new Promise((r) => setTimeout(r, 100)));
    expect(screen.queryByText("Lumogis couldn't load the names.")).toBeNull();
    expect(screen.getByRole("textbox", { name: TITLE })).toHaveValue("Mia");
    focusManager.setFocused(undefined);
  });

  it.each(["allow_lookups", "allow_cloud"])("is not shown at %s", async (level) => {
    const fetchImpl = names(level, []);
    mount(fetchImpl);
    await screen.findByRole("radiogroup", { name: "Your privacy level" });
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(vi.mocked(fetchImpl).mock.calls.filter(([i]) => String(i).includes("hidden-names"))).toEqual([]);
  });
});

describe("PrivacyView", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    seedSignedInDevice("u1");
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("a blocked-model link selects the cleaned level, and the offer reaches the page (LUM-1125)", async () => {
    const four = { privacy_text_cleaner: "on", privacy_choices: ["local_only", "allow_lookups", "allow_cleaned", "allow_cloud"] };
    mount(server("admin", "local_only", four), undefined, `?${ADMIN_TURN_ONLINE_AI_ON_PATH.split("?")[1]}`);
    expect(await screen.findByRole("radio", { name: /^Online AI, cleaned/ })).toBeChecked();
    cleanup();
    mount(server("admin", "local_only", four));
    expect(await screen.findByRole("radio", { name: /^Local only/ })).toBeChecked();
    cleanup();
    mount(server("admin", "allow_cloud", { ...four, privacy_cleaned_offer: true }));
    expect(await screen.findByTestId("cleaned-level-offer")).toBeInTheDocument();
  });

  it("shows an admin the household's three levels and what they do not cover", async () => {
    mount(server("admin", "local_only"));
    const group = await screen.findByRole("radiogroup", { name: "Household privacy level" });
    expect(within(group).getAllByRole("radio")).toHaveLength(3);
    expect(screen.getByText(PRIVACY_NOT_COVERED)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("shows a member at the middle level two choices", async () => {
    mount(server("user", "allow_lookups"));
    const group = await screen.findByRole("radiogroup", { name: "Your privacy level" });
    expect(within(group).getAllByRole("radio")).toHaveLength(2);
  });

  it("shows a member at Local only the sentence and no radio", async () => {
    mount(server("user", "local_only"));
    expect(await screen.findByText(LOCAL_ONLY_SENTENCE)).toBeInTheDocument();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it("focuses the page title when the tour handed off here", async () => {
    mount(server("user", "local_only"), { fromOnboarding: true });
    await screen.findByText(LOCAL_ONLY_SENTENCE);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Privacy", level: 1 })));
  });

  it("leaves focus alone on an ordinary visit", async () => {
    mount(server("user", "local_only"));
    await screen.findByText(LOCAL_ONLY_SENTENCE);
    expect(document.activeElement).not.toBe(screen.getByRole("heading", { name: "Privacy", level: 1 }));
  });
});
