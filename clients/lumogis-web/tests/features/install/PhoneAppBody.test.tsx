// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — the body of the tour's phone step and Settings → Phone app.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { PhoneAppBody } from "../../../src/features/install/PhoneAppBody";
import { INSTALL_COPY } from "../../../src/copy/install";
import type { PhoneAddress } from "../../../src/pwa/install/phoneAddress";
import type { Platform } from "../../../src/pwa/install/platform";

const install = { platform: { os: "desktop", browser: "chrome", standalone: false } as Platform, canPrompt: false };
const promptInstall = vi.fn(async () => "accepted" as const);
const phone = { status: "ready" as "ready" | "pending", address: {} as PhoneAddress };
const page = { loopback: true, secure: false };
const role = { value: "admin" as "admin" | "user" };

vi.mock("../../../src/pwa/install/useInstallState", () => ({
  useInstallState: () => ({ ...install, installed: false, promptInstall }),
}));
vi.mock("../../../src/pwa/install/usePhoneAddress", async () => {
  const { useState } = await import("react");
  return {
    usePhoneAddress: () => {
      const [usePlain, setUsePlain] = useState(false);
      const a = phone.address;
      return {
        status: phone.status,
        address: a,
        usePlain,
        setUsePlain,
        effectiveUrl: usePlain && a.plainAlternative ? a.plainAlternative : a.url,
        saveTyped: () => "ok" as const,
        clearTyped: () => {},
        refresh: async () => {},
      };
    },
  };
});
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ client: {} }),
  useUser: () => ({ id: "u1", email: "a@b.c", role: role.value }),
}));
vi.mock("../../../src/api/invites", async (orig) => ({
  ...(await orig<typeof import("../../../src/api/invites")>()),
  isLoopbackHost: () => page.loopback,
}));
vi.mock("../../../src/pwa/secureAddressCheck", async (orig) => ({
  ...(await orig<typeof import("../../../src/pwa/secureAddressCheck")>()),
  isSecurePageOrigin: () => page.secure,
}));

const SECURE = "https://kq7f3r2abcdefghijklmnopqrs.homes.lumogis.app";
const addr = (over: Partial<PhoneAddress>): PhoneAddress => ({
  url: null,
  source: null,
  plainAlternative: null,
  plainAlternativeSource: null,
  secureAddress: null,
  lanUnknown: false,
  detectionCannotWork: false,
  hostIsName: false,
  ...over,
});

function mount(props: React.ComponentProps<typeof PhoneAppBody>) {
  const qc = new QueryClient();
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <PhoneAppBody {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
const PAGE = { variant: "page" } as const;

describe("PhoneAppBody", () => {
  beforeEach(() => {
    install.platform = { os: "desktop", browser: "chrome", standalone: false };
    install.canPrompt = false;
    phone.status = "ready";
    phone.address = addr({ url: "http://192.168.1.20", source: "lan-origin" });
    page.loopback = false;
    page.secure = false;
    role.value = "admin";
    promptInstall.mockClear();
  });

  it("desktop with an address: the QR and the scan line", async () => {
    mount(PAGE);
    expect(await screen.findByRole("img", { name: "QR code for http://192.168.1.20" })).toBeInTheDocument();
    expect(screen.getByText(INSTALL_COPY.scanLine)).toBeInTheDocument();
  });

  it("while the address is being found: a status line, no code", () => {
    phone.status = "pending";
    mount(PAGE);
    expect(screen.getByRole("status")).toHaveTextContent(INSTALL_COPY.finding);
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("a secure-address code has a way out: the line, and a switch that moves the code to the plain address", async () => {
    const user = userEvent.setup();
    phone.address = addr({
      url: SECURE,
      source: "secure-address",
      secureAddress: SECURE,
      plainAlternative: "http://192.168.1.20",
      plainAlternativeSource: "lan-origin",
    });
    mount(PAGE);
    expect(await screen.findByRole("img", { name: `QR code for ${SECURE}` })).toBeInTheDocument();
    expect(screen.getByText(INSTALL_COPY.secureFallback)).toBeInTheDocument();
    await user.click(screen.getByRole("switch", { name: INSTALL_COPY.usePlainSwitch }));
    expect(await screen.findByRole("img", { name: "QR code for http://192.168.1.20" })).toBeInTheDocument();
  });

  it("tour, no address: no textbox, the note, and a button that hands off to the Phone page", async () => {
    const user = userEvent.setup();
    page.loopback = true;
    phone.address = addr({ lanUnknown: true });
    const onHandoff = vi.fn();
    mount({ variant: "tour", onHandoff, busy: false });
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.getByText(INSTALL_COPY.tourNoAddress)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Find my computer's address — this finishes the tour" }));
    expect(onHandoff).toHaveBeenCalledWith("/settings/phone");
  });

  it("tour: the handoff button is disabled while busy", () => {
    page.loopback = true;
    phone.address = addr({ lanUnknown: true });
    mount({ variant: "tour", onHandoff: vi.fn(), busy: true });
    expect(screen.getByRole("button", { name: /Find my computer's address/ })).toBeDisabled();
  });

  it("page, no address: the address form is open with one textbox", () => {
    page.loopback = true;
    phone.address = addr({ lanUnknown: true });
    mount(PAGE);
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
  });

  it("loopback page with a secure address and nothing else: the way out is a collapsed form (R9); the tour has no form", async () => {
    const user = userEvent.setup();
    page.loopback = true;
    phone.address = addr({ url: SECURE, source: "secure-address", secureAddress: SECURE, lanUnknown: true });
    const { unmount } = mount(PAGE);
    expect(screen.getByText(INSTALL_COPY.secureFallback)).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
    await user.click(screen.getByRole("button", { name: INSTALL_COPY.useDifferentAddress }));
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    unmount();
    mount({ variant: "tour", onHandoff: vi.fn(), busy: false });
    expect(screen.getByText(INSTALL_COPY.secureFallback)).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("loopback page with the computer's address: a code, a hedge, and a collapsed form prefilled with it", async () => {
    const user = userEvent.setup();
    page.loopback = true;
    phone.address = addr({ url: "http://192.168.1.20:3000", source: "admin-prefill" });
    mount(PAGE);
    expect(await screen.findByRole("img", { name: "QR code for http://192.168.1.20:3000" })).toBeInTheDocument();
    expect(screen.getByText(INSTALL_COPY.pinnedHedge)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: INSTALL_COPY.useDifferentAddress }));
    expect(screen.getByRole("textbox")).toHaveValue("http://192.168.1.20:3000");
  });

  it("a LAN page has no form at all, and no hedge", async () => {
    mount(PAGE);
    await screen.findByRole("img");
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByText(INSTALL_COPY.pinnedHedge)).toBeNull();
  });

  it("a named address warns that a phone may not resolve it", () => {
    phone.address = addr({ url: "http://lumogis.local", source: "lan-origin", hostIsName: true });
    mount(PAGE);
    expect(screen.getByText(INSTALL_COPY.hostIsNameLine)).toBeInTheDocument();
  });

  it("an unknown mobile: steps, and no code", () => {
    install.platform = { os: "other", browser: "other", standalone: false };
    mount(PAGE);
    expect(screen.getByText(INSTALL_COPY.otherSteps)).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("Android on plain HTTP with no secure address: says what Chrome really offers", () => {
    install.platform = { os: "android", browser: "chrome", standalone: false };
    phone.address = addr({ url: "http://192.168.1.20", source: "lan-origin" });
    mount(PAGE);
    expect(screen.getByText(/Chrome can add a shortcut from its/)).toBeInTheDocument();
  });

  it("Android with an install prompt: an Install button that calls the store", async () => {
    const user = userEvent.setup();
    install.platform = { os: "android", browser: "chrome", standalone: false };
    install.canPrompt = true;
    mount(PAGE);
    await user.click(screen.getByRole("button", { name: "Install Lumogis" }));
    expect(promptInstall).toHaveBeenCalledTimes(1);
  });

  it("iPhone Safari on plain HTTP with a secure address: the secure link comes first, with the sign-in note", () => {
    install.platform = { os: "ios", browser: "safari", standalone: false };
    phone.address = addr({ url: SECURE, source: "secure-address", secureAddress: SECURE });
    mount(PAGE);
    expect(screen.getByRole("link", { name: "Open the secure address" })).toHaveAttribute("href", SECURE);
    expect(screen.getByText("You'll sign in again there.")).toBeInTheDocument();
    expect(screen.getByText("Add to Home Screen")).toBeInTheDocument();
  });

  it("iPhone Chrome gets Chrome's steps; iPhone Firefox is sent to Safari", () => {
    install.platform = { os: "ios", browser: "chrome", standalone: false };
    const { unmount } = mount(PAGE);
    expect(screen.getByText(/in the address bar, or in the ⋯ menu/)).toBeInTheDocument();
    unmount();
    install.platform = { os: "ios", browser: "firefox", standalone: false };
    mount(PAGE);
    expect(screen.getByText(/open this page in Safari/)).toBeInTheDocument();
  });

  it("an installed phone app says so", () => {
    install.platform = { os: "ios", browser: "safari", standalone: true };
    mount(PAGE);
    expect(screen.getByText(INSTALL_COPY.installedHere)).toBeInTheDocument();
  });

  it("plain HTTP: an admin is pointed at Home address; a member is not; https shows neither", () => {
    const { unmount } = mount(PAGE);
    expect(screen.getByText(INSTALL_COPY.httpsLine)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Settings → Home address/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: INSTALL_COPY.remoteAccessLink })).toBeInTheDocument();
    unmount();
    role.value = "user";
    const { unmount: u2 } = mount(PAGE);
    expect(screen.queryByText(/Home address/)).toBeNull();
    expect(screen.getByRole("link", { name: INSTALL_COPY.remoteAccessLink })).toBeInTheDocument();
    u2();
    page.secure = true;
    mount(PAGE);
    expect(screen.queryByText(INSTALL_COPY.httpsLine)).toBeNull();
  });

  it("the tour variant never asks for a server address or token", () => {
    page.loopback = true;
    phone.address = addr({ lanUnknown: true });
    const { container } = mount({ variant: "tour", onHandoff: vi.fn(), busy: false });
    expect(container.textContent).not.toMatch(/server address|API token/i);
  });
});
