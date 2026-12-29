// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1210 — Settings → Lumogis in your browser: the connection code, the connected browsers, and
// what a phone sees; and that browser keys are told apart from AI apps' tokens.

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { parseCode } from "../../../extension/src/connection";
import { ApiClient } from "../../../src/api/client";
import type { McpTokenRow } from "../../../src/api/mcpTokens";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { BrowserSearchView } from "../../../src/features/me/BrowserSearchView";
import { MeMcpTokensView } from "../../../src/features/me/MeMcpTokensView";
import {
  accessLabel,
  adminResetConsequence,
  selfPasswordConsequence,
  signOutEverywhereConsequence,
} from "../../../src/features/me/mcpTokenDisplay";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const DESKTOP = window.navigator.userAgent;
const CHROME = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36";
const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Mobile/15E148 Safari/604.1";
const FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:150.0) Gecko/20100101 Firefox/150.0";
const KEY = `lmcp_${"a2".repeat(22)}b`;

const row = (id: string, label: string, scopes: string[]): McpTokenRow => ({
  id, label, scopes, created_at: "2026-12-01T10:00:00Z", last_used_at: null, expires_at: "2099-12-01T10:00:00Z",
});
const rows = [row("b1", "Family laptop", ["browser:read"]), row("p1", "My iPhone", ["capture:write"]), row("a1", "Claude Desktop", ["mcp:read"])];

function mount(view: JSX.Element = <BrowserSearchView />) {
  const posted: unknown[] = [];
  const deleted: string[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path === "/api/v1/auth/me") return jsonResponse(200, { id: "u1", email: "a@home.lan", role: "user" });
    if (path === "/api/v1/me/mcp-tokens" && init?.method === "POST") {
      posted.push(JSON.parse(String(init.body)));
      return jsonResponse(201, { plaintext: KEY });
    }
    if (init?.method === "DELETE") {
      deleted.push(path);
      return jsonResponse(200, rows[0]);
    }
    if (path === "/api/v1/me/mcp-tokens") return jsonResponse(200, rows);
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
  const tokens = new AccessTokenStore();
  render(
    <AuthProvider client={new ApiClient({ tokens, fetchImpl })} tokens={tokens} skipRefreshOnMount>
      <MemoryRouter>{view}</MemoryRouter>
    </AuthProvider>,
  );
  return { posted, deleted };
}

const as = (userAgent: string): void =>
  void Object.defineProperty(window.navigator, "userAgent", { configurable: true, value: userAgent });

beforeEach(() => {
  seedSignedInDevice("u1");
  as(CHROME);
});
afterEach(() => as(DESKTOP));

describe("Lumogis in your browser", () => {
  it("lists only connected browsers and offers the download", async () => {
    mount();
    expect(await screen.findByText("Family laptop")).toBeInTheDocument();
    expect(screen.queryByText("My iPhone")).toBeNull();
    expect(screen.queryByText("Claude Desktop")).toBeNull();
    expect(screen.getByRole("link", { name: "Download the extension" })).toHaveAttribute("href", "/lumogis-browser-extension.zip");
    expect(screen.getByText(/chrome:\/\/extensions/)).toBeInTheDocument();
  });

  it("makes a code the panel can read, shown once", async () => {
    const user = userEvent.setup();
    const { posted } = mount();
    await user.type(await screen.findByLabelText("Browser name"), "Desk");
    await user.click(screen.getByRole("button", { name: "Make a connection code" }));
    const dialog = await screen.findByRole("dialog", { name: "Your connection code" });
    expect(posted).toEqual([{ label: "Desk", scopes: ["browser:read"] }]);
    expect(dialog).toHaveTextContent("Paste this into the Lumogis panel.");
    const code = dialog.querySelector("pre")!.textContent!;
    expect(parseCode(code)).toEqual({ origin: window.location.origin, key: KEY });
  });

  it("selects the code when the page has no clipboard", async () => {
    const user = userEvent.setup();
    Object.defineProperty(window.navigator, "clipboard", { configurable: true, value: undefined });
    mount();
    await user.type(await screen.findByLabelText("Browser name"), "Desk");
    await user.click(screen.getByRole("button", { name: "Make a connection code" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Copy to clipboard" }));
    expect(within(dialog).getByRole("status")).toHaveTextContent("The text is selected");
    expect(window.getSelection()?.toString()).toContain("lumogis1.");
  });

  it("disconnects a browser after asking", async () => {
    const user = userEvent.setup();
    const { deleted } = mount();
    await user.click(await screen.findByRole("button", { name: "Actions for Family laptop" }));
    await user.click(await screen.findByRole("menuitem", { name: "Disconnect" }));
    expect(deleted).toEqual([]);
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Disconnect" }));
    await vi.waitFor(() => expect(deleted).toEqual(["/api/v1/me/mcp-tokens/b1"]));
  });

  it.each([["a phone", IPHONE], ["Firefox", FIREFOX]])("on %s says it needs a computer and still lists the browsers", async (_n, ua) => {
    as(ua);
    mount();
    expect(await screen.findByText("Family laptop")).toBeInTheDocument();
    expect(screen.getByText(/needs Chrome or Edge on a computer/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Download the extension" })).toBeNull();
    expect(screen.queryByLabelText("Browser name")).toBeNull();
  });
});

describe("browser keys elsewhere", () => {
  it("are not listed among connected AI apps", async () => {
    mount(<MeMcpTokensView />);
    expect(await screen.findByText("Claude Desktop")).toBeInTheDocument();
    expect(screen.queryByText("Family laptop")).toBeNull();
  });

  it("are labelled and named when something will end them", () => {
    expect(accessLabel(["browser:read"])).toBe("Browser: reads offers only");
    for (const text of [selfPasswordConsequence(0, 0, 1), signOutEverywhereConsequence(0, 0, 1), adminResetConsequence("a@b", 0, 0, 1)]) {
      expect(text).toContain("Connected browsers are disconnected too.");
      expect(text).not.toContain("Phone keys");
    }
    expect(selfPasswordConsequence(0, 1)).not.toContain("browsers");
  });
});
