// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-978 — Settings → Phone app: phone keys, the bookmark, and what each device sees.

import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { McpTokenRow } from "../../../src/api/mcpTokens";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { bookmarkletHref } from "../../../src/features/install/bookmarklet";
import { ShareSections } from "../../../src/features/install/ShareSections";
import { MeMcpTokensView } from "../../../src/features/me/MeMcpTokensView";
import { selfPasswordConsequence } from "../../../src/features/me/mcpTokenDisplay";
import { usePhoneAddress } from "../../../src/pwa/install/usePhoneAddress";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const DESKTOP = window.navigator.userAgent;
const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Mobile/15E148 Safari/604.1";
const ANDROID = "Mozilla/5.0 (Linux; Android 16; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Mobile Safari/537.36";

const key = (over: Partial<McpTokenRow>): McpTokenRow => ({
  id: "k1",
  label: "My iPhone",
  created_at: "2026-12-01T10:00:00Z",
  scopes: ["capture:write"],
  last_used_at: null,
  expires_at: "2099-12-01T10:00:00Z",
  ...over,
});

function mount(rows: McpTokenRow[], view: JSX.Element = <ShareSections />) {
  const posted: unknown[] = [];
  const deleted: string[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path === "/api/v1/auth/me") return jsonResponse(200, { id: "u1", email: "a@home.lan", role: "user" });
    if (path === "/api/v1/secure-address") return jsonResponse(200, { url: "https://abc.homes.lumogis.app" });
    if (path === "/api/v1/me/mcp-tokens" && init?.method === "POST") {
      posted.push(JSON.parse(String(init.body)));
      return jsonResponse(201, { plaintext: "lmcp_secret", token: key({ id: "new" }) });
    }
    if (init?.method === "DELETE") {
      deleted.push(path);
      return jsonResponse(200, key({}));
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

function as(userAgent: string): void {
  Object.defineProperty(window.navigator, "userAgent", { configurable: true, value: userAgent });
}

beforeEach(() => seedSignedInDevice("u1"));
afterEach(() => as(DESKTOP));

describe("phone keys", () => {
  it("lists only phone keys, with their last use and end date", async () => {
    mount([
      key({}),
      key({ id: "k2", label: "Old iPad", last_used_at: "2026-12-20T09:00:00Z", expires_at: "2020-01-01T00:00:00Z" }),
      key({ id: "k3", label: "Claude Desktop", scopes: ["mcp:read"] }),
    ]);
    const items = within((await screen.findByText("My iPhone")).closest("ul")!);
    expect(items.getByText(/Never used\. Works until/)).toBeInTheDocument();
    expect(items.getByText(/Last used .*\. Stopped working/)).toBeInTheDocument();
    expect(screen.queryByText("Claude Desktop")).toBeNull();
  });

  it("creates a key that only saves notes, and shows it once with the address to type", async () => {
    const user = userEvent.setup();
    const { posted } = mount([]);
    await user.type(await screen.findByLabelText("Phone key name"), " My iPhone ");
    await user.click(screen.getByRole("button", { name: "Create a phone key" }));
    const dialog = await screen.findByRole("dialog", { name: "Your new phone key" });
    expect(posted).toEqual([{ label: "My iPhone", scopes: ["capture:write"] }]);
    expect(dialog).toHaveTextContent("lmcp_secret");
    expect(dialog).not.toHaveTextContent("http://localhost");
  });

  it("shows the address typed above, and drops it when it is forgotten", async () => {
    const user = userEvent.setup();
    function Typed(): JSX.Element {
      const pa = usePhoneAddress();
      return (
        <>
          <button onClick={() => pa.saveTyped("192.168.1.20")}>type</button>
          <button onClick={() => pa.clearTyped()}>forget</button>
          <ShareSections />
        </>
      );
    }
    mount([], <Typed />);
    const create = async (): Promise<HTMLElement> => {
      await user.type(await screen.findByLabelText("Phone key name"), "x");
      await user.click(screen.getByRole("button", { name: "Create a phone key" }));
      return screen.findByRole("dialog", { name: "Your new phone key" });
    };
    await user.click(screen.getByText("type"));
    const dialog = await create();
    await vi.waitFor(() => expect(dialog).toHaveTextContent("Lumogis address: http://192.168.1.20"));
    fireEvent.click(screen.getByText("forget"));
    await vi.waitFor(() => expect(dialog).not.toHaveTextContent("192.168.1.20"));
  });

  it("revokes a key after asking", async () => {
    const user = userEvent.setup();
    const { deleted } = mount([key({})]);
    await user.click(await screen.findByRole("button", { name: "Actions for My iPhone" }));
    await user.click(await screen.findByRole("menuitem", { name: "Revoke" }));
    expect(deleted).toEqual([]);
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Revoke" }));
    await vi.waitFor(() => expect(deleted).toEqual(["/api/v1/me/mcp-tokens/k1"]));
  });

  it("are not listed among connected AI apps", async () => {
    mount([key({}), key({ id: "k3", label: "Claude Desktop", scopes: ["mcp:read"] })], <MeMcpTokensView />);
    expect(await screen.findByText("Claude Desktop")).toBeInTheDocument();
    expect(screen.queryByText("My iPhone")).toBeNull();
  });

  it("are named when a password change will end them", () => {
    expect(selfPasswordConsequence(0, 1)).toContain("Phone keys stop working too");
    expect(selfPasswordConsequence(2)).not.toContain("Phone keys");
  });
});

describe("what each device sees", () => {
  const titles = async (): Promise<string[]> => {
    await screen.findByLabelText("Phone key name");
    return screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent ?? "");
  };
  it("a computer: everything", async () => {
    mount([]);
    expect(await titles()).toEqual([
      "Share from an iPhone or iPad",
      "Phone keys",
      "Share from an Android phone",
      "Save from your computer's browser",
    ]);
  });
  it("an iPhone: the Shortcut and the keys", async () => {
    as(IPHONE);
    mount([]);
    expect(await titles()).toEqual(["Share from an iPhone or iPad", "Phone keys"]);
  });
  it("an Android phone: its own share menu and the keys", async () => {
    as(ANDROID);
    mount([]);
    expect(await titles()).toEqual(["Phone keys", "Share from an Android phone"]);
  });
});

describe("the bookmark", () => {
  /** Run the bookmark's code as a browser would, on a page with this title and selection. */
  function run(origin: string, page: { href: string; title: string; selection: string }): URL {
    const open = vi.fn();
    const code = decodeURIComponent(bookmarkletHref(origin).replace(/^javascript:/, ""));
    new Function("window", "location", "document", "getSelection", code)(
      { open },
      { href: page.href },
      { title: page.title },
      () => page.selection,
    );
    expect(open).toHaveBeenCalledTimes(1);
    return new URL(String(open.mock.calls[0]![0]));
  }
  const words = (url: URL): URLSearchParams => new URLSearchParams(url.hash.slice(1));

  it("opens this Lumogis with the page's link, title and selection", () => {
    const url = run("https://home.example:8443", { href: "https://a.example/?q=1&r=2#x", title: "A & B", selection: "chosen +words" });
    expect(url.origin + url.pathname).toBe("https://home.example:8443/capture");
    // Behind the "#", so nothing of it reaches a server or its log.
    expect(url.search).toBe("");
    expect(Object.fromEntries(words(url))).toEqual({ url: "https://a.example/?q=1&r=2#x", title: "A & B", text: "chosen +words" });
  });

  it("leaves text out when nothing is selected, and cuts a long selection without breaking an emoji", () => {
    expect(words(run("https://h.example", { href: "https://a.example/", title: "t", selection: "" })).has("text")).toBe(false);
    const long = run("https://h.example", { href: "https://a.example/", title: "t", selection: "a".repeat(3999) + "😀😀" });
    expect(words(long).get("text")).toBe("a".repeat(3999));
  });

  it("is a real link to drag; clicking it here does not run it", async () => {
    mount([]);
    const link = await screen.findByRole("link", { name: "Save to Lumogis" });
    expect(link.getAttribute("href")).toBe(bookmarkletHref(window.location.origin));
    const click = new MouseEvent("click", { bubbles: true, cancelable: true });
    link.dispatchEvent(click);
    expect(click.defaultPrevented).toBe(true);
  });
});
