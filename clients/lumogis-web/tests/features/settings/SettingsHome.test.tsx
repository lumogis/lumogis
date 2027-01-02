// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1048 (item 12, P4) — the Settings index shows each row's current value and names
// the row "<title>, <value>"; an Add row keeps its rowTitle() name with "Add" visible; a
// row without a value keeps its purpose line; Sign out is the last thing, in red.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MeShellState } from "../../../src/api/meShell";

// The stored credential rows `GET /api/v1/me/connector-credentials` returns; a case may set it.
let connectorItems: Array<{ connector: string }> = [];
afterEach(() => {
  connectorItems = [];
});

const getJson = vi.fn(async (url: string): Promise<unknown> => {
  if (url === "/api/v1/models") {
    return { models: [{ id: "llama3.2", label: "Llama 3.2", is_local: true }], default_model_id: "llama3.2" };
  }
  if (url === "/api/v1/me/connector-credentials") return { items: connectorItems };
  throw new Error(`unexpected ${url}`);
});
const authValue = { client: { getJson }, logout: vi.fn(async () => {}) };
vi.mock("../../../src/auth/AuthProvider", () => ({
  useUser: () => ({ id: "u1", email: "anna@home.lan", role: "admin" }),
  useAuth: () => authValue,
}));

import { SettingsHome } from "../../../src/features/settings/SettingsHome";

function flags(over: Partial<MeShellState> = {}): MeShellState {
  return {
    email_connected: false, can_act: false, pending_approvals: 0, voice_available: false,
    online_ai_allowed: false, knowledge_graph_on: false, web_search_available: false, calendar_on: false, feeds_on: false, paperless_on: false,
    mailbox_count: 0, account_label: null, ...over,
  };
}

function renderHome(shell: MeShellState) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <SettingsHome viewer={{ isAdmin: true, devTools: false, shell: { state: "ready", flags: shell } }} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("SettingsHome row values", () => {
  it("names the AI models row with its value and shows it", async () => {
    renderHome(flags());
    const link = await screen.findByRole("link", { name: "AI models, Llama 3.2 · at home only" });
    expect(within(link).getByText("Llama 3.2 · at home only")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Look and feel, System" })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Connected services, None yet · Add" })).toBeInTheDocument();
  });

  it("an Add row keeps its accessible name; visible title Email and value Add", () => {
    renderHome(flags());
    const link = screen.getByRole("link", { name: "Email · Add your mailbox" });
    expect(within(link).getByText("Email")).toBeInTheDocument();
    expect(within(link).getByText("Add")).toBeInTheDocument();
  });

  it("Connected services does not count mailboxes (they are Email's) or the test connector", async () => {
    connectorItems = [{ connector: "imap" }, { connector: "smtp" }, { connector: "testconnector" }, { connector: "ntfy" }];
    renderHome(flags({ email_connected: true, mailbox_count: 1 }));
    expect(await screen.findByRole("link", { name: "Connected services, 1 connected" })).toBeInTheDocument();
  });

  it("with mailboxes the Email row says how many", () => {
    renderHome(flags({ email_connected: true, mailbox_count: 2 }));
    expect(screen.getByRole("link", { name: "Email, 2 mailboxes" })).toBeInTheDocument();
  });

  it("a row without a value shows its purpose line; no row says undefined or Loading", async () => {
    renderHome(flags());
    const profile = screen.getByRole("link", { name: /^Profile/ });
    expect(profile).not.toHaveAttribute("aria-label");
    expect(profile.textContent?.length).toBeGreaterThan("Profile".length);
    await waitFor(() => expect(getJson).toHaveBeenCalled());
    const home = screen.getByTestId("settings-home");
    expect(home.textContent).not.toMatch(/undefined|Loading/);
  });

  it("Sign out is the last element, a red button", () => {
    renderHome(flags());
    const home = screen.getByTestId("settings-home");
    const buttons = within(home).getAllByRole("button");
    const signOut = buttons[buttons.length - 1]!;
    expect(signOut).toHaveAccessibleName("Sign out");
    expect(signOut.className).toMatch(/text-destructive/);
    expect(home.lastElementChild?.contains(signOut)).toBe(true);
  });

  // LUM-1081 (D5): SettingsHome moved onto RowList/Row; its e2e selectors run in the full
  // suite only, so the DOM shape is held here.
  it("every row is one ring-inset min-h-14 link in a role=list, values keep their test ids", async () => {
    renderHome(flags());
    await screen.findByRole("link", { name: "AI models, Llama 3.2 · at home only" });
    const home = screen.getByTestId("settings-home");
    const lists = within(home).getAllByRole("list");
    expect(lists.length).toBeGreaterThan(0);
    for (const list of lists) expect(list).toHaveAttribute("role", "list");
    const items = within(home).getAllByRole("listitem");
    for (const item of items) {
      const links = within(item).getAllByRole("link");
      expect(links).toHaveLength(1);
      expect(links[0].className).toContain("min-h-14");
      expect(links[0].className).toContain("ring-inset");
    }
    expect(screen.getByTestId("settings-row-value-models")).toHaveTextContent("Llama 3.2 · at home only");
  });
});
