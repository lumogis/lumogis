// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — the iPhone "add to Home Screen" sheet: when it shows, and when it must not.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IosInstallSheet } from "../../src/components/IosInstallSheet";
import { INSTALL_SHEET_KEY, SNOOZE_MS } from "../../src/pwa/install/dismissal";
import type { PhoneAddress } from "../../src/pwa/install/phoneAddress";
import type { Platform } from "../../src/pwa/install/platform";
import { SECURE_ADDRESS_NOTICE_DISMISS_KEY } from "../../src/pwa/secureAddressDismissal";

const install = { platform: { os: "ios", browser: "safari", standalone: false } as Platform };
const phone = { status: "ready" as "ready" | "pending", address: {} as PhoneAddress };
const phoneArgs = vi.fn();
const page = { secure: false };

vi.mock("../../src/pwa/install/useInstallState", () => ({
  useInstallState: () => ({ platform: install.platform, canPrompt: false, installed: false, promptInstall: vi.fn() }),
}));
vi.mock("../../src/pwa/install/usePhoneAddress", () => ({
  usePhoneAddress: (opts: unknown) => {
    phoneArgs(opts);
    return { status: phone.status, address: phone.address, isPlaceholder: false };
  },
}));
vi.mock("../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client: {} }) }));
vi.mock("../../src/pwa/secureAddressCheck", async (orig) => ({
  ...(await orig<typeof import("../../src/pwa/secureAddressCheck")>()),
  isSecurePageOrigin: () => page.secure,
}));

const SECURE = "https://kq7f3r2abcdefghijklmnopqrs.homes.lumogis.app";
const addr = (over: Partial<PhoneAddress> = {}): PhoneAddress => ({
  url: "http://192.168.1.20",
  source: "lan-origin",
  plainAlternative: null,
  plainAlternativeSource: null,
  secureAddress: null,
  lanUnknown: false,
  detectionCannotWork: false,
  hostIsName: false,
  ...over,
});

const SHEET = "lumogis-ios-install-sheet";
const sheet = () => screen.queryByTestId(SHEET);
const NOW = new Date("2026-11-25T12:00:00Z").getTime();

function mount(completedAt: string | null = "2026-11-01T00:00:00Z") {
  const qc = new QueryClient();
  qc.setQueryData(["me", "onboarding"], { completed_at: completedAt });
  const tree = () => (
    <QueryClientProvider client={qc}>
      <IosInstallSheet />
    </QueryClientProvider>
  );
  const view = render(tree());
  // A new element each time: re-rendering the same element object would bail out.
  return { qc, ...view, again: () => view.rerender(tree()) };
}

const advance = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

describe("IosInstallSheet", () => {
  beforeEach(() => {
    vi.useFakeTimers({ now: NOW });
    install.platform = { os: "ios", browser: "safari", standalone: false };
    phone.status = "ready";
    phone.address = addr();
    page.secure = false;
    phoneArgs.mockClear();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("appears 3 s after it becomes eligible, not before", async () => {
    mount();
    await advance(2999);
    expect(sheet()).toBeNull();
    await advance(1);
    expect(sheet()).not.toBeNull();
    expect(screen.getByRole("heading", { name: "Add Lumogis to your Home Screen" })).toBeInTheDocument();
  });

  it("never appears while the tour is open (onboarding not completed)", async () => {
    mount(null);
    await advance(10_000);
    expect(sheet()).toBeNull();
  });

  it("the timer starts when the tour ends, not at mount: +2 999 ms no, +3 000 ms yes", async () => {
    const { qc } = mount(null);
    await advance(10_000);
    act(() => qc.setQueryData(["me", "onboarding"], { completed_at: "2026-11-25T12:00:10Z" }));
    // act() holds React's effects until it exits, so let the query notify and the timer start first.
    await advance(1);
    await advance(2990);
    expect(sheet()).toBeNull();
    await advance(20);
    expect(sheet()).not.toBeNull();
  });

  it("a snooze written in the same tick the tour ends wins: storage is read when the timer fires", async () => {
    const { qc } = mount(null);
    await advance(10_000);
    act(() => {
      qc.setQueryData(["me", "onboarding"], { completed_at: "2026-11-25T12:00:10Z" });
      localStorage.setItem(INSTALL_SHEET_KEY, JSON.stringify({ snoozedUntil: NOW + SNOOZE_MS }));
    });
    await advance(5000);
    expect(sheet()).toBeNull();
  });

  it("asks for the address only when eligible (desktop: { enabled: false })", async () => {
    install.platform = { os: "desktop", browser: "chrome", standalone: false };
    mount();
    await advance(5000);
    expect(phoneArgs).toHaveBeenCalledWith({ enabled: false });
    expect(phoneArgs).not.toHaveBeenCalledWith({ enabled: true });
    expect(sheet()).toBeNull();
  });

  it.each([
    ["Android", { os: "android", browser: "chrome", standalone: false }],
    ["an installed iPhone app", { os: "ios", browser: "safari", standalone: true }],
  ])("never on %s", async (_n, platform) => {
    install.platform = platform as Platform;
    mount();
    await advance(5000);
    expect(sheet()).toBeNull();
  });

  it.each([
    ["never", "never"],
    ["a future snooze", JSON.stringify({ snoozedUntil: NOW + SNOOZE_MS })],
  ])("not with a stored record: %s", async (_n, value) => {
    localStorage.setItem(INSTALL_SHEET_KEY, value);
    mount();
    await advance(5000);
    expect(sheet()).toBeNull();
  });

  it("Not now snoozes for 14 days and closes; Don't show again is for good", async () => {
    const first = mount();
    await advance(3000);
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(JSON.parse(localStorage.getItem(INSTALL_SHEET_KEY) as string).snoozedUntil).toBe(NOW + 3000 + SNOOZE_MS);
    await advance(500);
    expect(sheet()).toBeNull();
    first.unmount();

    localStorage.clear();
    mount();
    await advance(3000);
    fireEvent.click(screen.getByRole("button", { name: "Don't show again" }));
    expect(localStorage.getItem(INSTALL_SHEET_KEY)).toBe("never");
  });

  it("Escape is Not now", async () => {
    mount();
    await advance(3000);
    fireEvent.keyDown(screen.getByTestId(SHEET), { key: "Escape" });
    await advance(500);
    expect(localStorage.getItem(INSTALL_SHEET_KEY)).toContain("snoozedUntil");
    expect(sheet()).toBeNull();
  });

  it("plain HTTP + a secure address the notice was dismissed for: the main action opens it, and following it snoozes", async () => {
    phone.address = addr({ url: SECURE, source: "secure-address", secureAddress: SECURE });
    localStorage.setItem(SECURE_ADDRESS_NOTICE_DISMISS_KEY, SECURE);
    mount();
    await advance(3000);
    const link = screen.getByRole("link", { name: "Open the secure address" });
    expect(link).toHaveAttribute("href", SECURE);
    expect(screen.getByText("You'll sign in again there.")).toBeInTheDocument();
    link.addEventListener("click", (e) => e.preventDefault());
    fireEvent.click(link);
    expect(JSON.parse(localStorage.getItem(INSTALL_SHEET_KEY) as string).snoozedUntil).toBeGreaterThan(NOW);
  });

  it("R10: a secure address the notice was NOT dismissed for → the sheet gives way to the notice", async () => {
    phone.address = addr({ url: SECURE, source: "secure-address", secureAddress: SECURE });
    mount();
    await advance(10_000);
    expect(sheet()).toBeNull();
  });

  it("waits for the address: not open at 3 000 ms while it is pending; opens when it settles", async () => {
    phone.status = "pending";
    const { again } = mount();
    await advance(3000);
    expect(sheet()).toBeNull();
    phone.status = "ready";
    await advance(500);
    act(() => again());
    await advance(10);
    expect(sheet()).not.toBeNull();
  });

  it("says how to get out for someone who already added it, and the sheet can scroll on a small screen", async () => {
    mount();
    await advance(3000);
    expect(screen.getByText("Already added it? Tap Don't show again.")).toBeInTheDocument();
    // LUM-1048: the cap and the scroll now come from the bottom-sheet primitive, capped to
    // the visible screen (`.lumogis-layer-viewport`) instead of 85dvh.
    const cls = screen.getByTestId(SHEET).className;
    expect(cls).toContain("data-[side=bottom]:max-h-[calc(100%-1.5rem)]");
    expect(cls).toContain("data-[side=bottom]:overflow-y-auto");
  });

  it("LUM-1048: the sheet's Close button is Not now (it snoozes and closes)", async () => {
    mount();
    await advance(3000);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await advance(500);
    expect(JSON.parse(localStorage.getItem(INSTALL_SHEET_KEY) as string).snoozedUntil).toBe(NOW + 3000 + SNOOZE_MS);
    expect(sheet()).toBeNull();
  });

  it("plain HTTP with no secure address says what needs one; the steps are the browser's", async () => {
    mount();
    await advance(3000);
    expect(screen.getByText("Notifications and offline use need the secure address.")).toBeInTheDocument();
    expect(screen.getByText("Add to Home Screen")).toBeInTheDocument();
  });
});
