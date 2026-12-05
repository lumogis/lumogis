// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — the one tour step list. No step asks for an address or a token, none hedges.

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { tourSteps, type HandoffTarget } from "../../../src/features/onboarding/tourSteps";
import type { Platform } from "../../../src/pwa/install/platform";

const DESKTOP: Platform = { os: "desktop", browser: "chrome", standalone: false };
const IPHONE_APP: Platform = { os: "ios", browser: "safari", standalone: true };
const noAddress = {
  url: null,
  source: null,
  plainAlternative: null,
  plainAlternativeSource: null,
  secureAddress: null,
  lanUnknown: true,
  detectionCannotWork: false,
  hostIsName: false,
};

const download = { value: null as unknown };
vi.mock("../../../src/features/setup/useModelDownload", () => ({
  useModelDownload: () => download.value,
}));
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "u1", email: "a@b.c", role: "admin" } }),
  useUser: () => ({ id: "u1", email: "a@b.c", role: "admin" }),
}));
// The phone step reads the device and the address; neither is the subject here.
vi.mock("../../../src/pwa/install/useInstallState", () => ({
  useInstallState: () => ({
    platform: { os: "desktop", browser: "chrome", standalone: false },
    canPrompt: false,
    installed: false,
    promptInstall: vi.fn(),
  }),
}));
vi.mock("../../../src/pwa/install/usePhoneAddress", () => ({
  usePhoneAddress: () => ({
    status: "ready",
    isPlaceholder: false,
    address: noAddress,
    usePlain: false,
    setUsePlain: () => {},
    effectiveUrl: null,
    saveTyped: () => "ok",
    clearTyped: () => {},
    refresh: async () => {},
  }),
}));

function renderStep(step: ReturnType<typeof tourSteps>[number], onHandoff: (to: HandoffTarget) => void = () => {}) {
  const { Body } = step;
  return render(
    <MemoryRouter>
      <Body busy={false} onHandoff={onHandoff} />
    </MemoryRouter>,
  );
}

describe("tourSteps", () => {
  it("admin flow", () => {
    expect(tourSteps(null, { platform: DESKTOP }).map((s) => s.label)).toEqual([
      "Welcome",
      "Add a first document",
      "Local or online AI",
      "Use Lumogis on your phone",
      "Done",
    ]);
    expect(tourSteps(null, { platform: DESKTOP }).map((s) => s.key)).toEqual([
      "welcome",
      "firstDocument",
      "ai",
      "phone",
      "done",
    ]);
  });

  it("member flow starts with Your household", () => {
    const labels = tourSteps({ allows_shared: true }, { platform: DESKTOP }).map((s) => s.label);
    expect(labels[0]).toBe("Your household");
    expect(labels.slice(1)).toEqual([
      "Welcome",
      "Add a first document",
      "Local or online AI",
      "Use Lumogis on your phone",
      "Done",
    ]);
  });

  it("an installed iPhone app leaves the phone step out; an installed desktop app keeps it (R1)", () => {
    expect(tourSteps(null, { platform: IPHONE_APP })).toHaveLength(4);
    expect(tourSteps(null, { platform: IPHONE_APP }).map((s) => s.key)).not.toContain("phone");
    expect(tourSteps(null, { platform: { ...DESKTOP, standalone: true } }).map((s) => s.key)).toContain("phone");
  });

  it("Done keeps the secure-address line exactly when there is no phone step (R2)", () => {
    for (const platform of [DESKTOP, IPHONE_APP]) {
      const steps = tourSteps(null, { platform });
      const done = steps[steps.length - 1];
      const { container, unmount } = renderStep(done);
      const hasPhone = steps.some((s) => s.key === "phone");
      expect(container.textContent?.includes("Settings → Home address")).toBe(!hasPhone);
      unmount();
    }
  });

  it("the phone step with no address hands off to the Phone page, and never shows a textbox", async () => {
    const onHandoff = vi.fn();
    const phone = tourSteps(null, { platform: DESKTOP }).find((s) => s.key === "phone")!;
    renderStep(phone, onHandoff);
    expect(screen.queryByRole("textbox")).toBeNull();
    await userEvent.setup().click(
      screen.getByRole("button", { name: "Find my computer's address — this finishes the tour" }),
    );
    expect(onHandoff).toHaveBeenCalledWith("/settings/phone");
  });

  it("every step list keeps the same Body identity across rebuilds (no remount)", () => {
    const a = tourSteps(null, { platform: DESKTOP }).find((s) => s.key === "phone")!;
    const b = tourSteps(null, { platform: DESKTOP }).find((s) => s.key === "phone")!;
    expect(a.Body).toBe(b.Body);
  });

  it("no step asks for an address or a token, and none hedges or has a textbox", () => {
    for (const invite of [null, { allows_shared: true }, { allows_shared: false }]) {
      for (const step of tourSteps(invite, { platform: DESKTOP })) {
        const { container, unmount } = renderStep(step);
        const text = container.textContent ?? "";
        expect(text).not.toMatch(/API token/i);
        expect(text).not.toMatch(/server address/i);
        expect(text).not.toMatch(/evolving/i);
        expect(text).not.toMatch(/models, and permissions/);
        expect(text).not.toMatch(/if you are unsure/i);
        expect(screen.queryByRole("textbox")).toBeNull();
        unmount();
      }
    }
  });

  it("the household step says what is true for each setting of allows_shared", () => {
    const on = renderStep(tourSteps({ allows_shared: true }, { platform: DESKTOP })[0]);
    expect(on.container.textContent).toContain("stays private to you unless you share it");
    on.unmount();
    const off = renderStep(tourSteps({ allows_shared: false }, { platform: DESKTOP })[0]);
    expect(off.container.textContent).toContain("Sharing with the household is not turned on");
  });

  it("the first-document step says the reading waits for the download, only while it runs", () => {
    const step = tourSteps(null, { platform: DESKTOP })[1];
    download.value = { state: "downloading", items: [], seconds_left: null, reason: null };
    const during = renderStep(step);
    expect(during.container.textContent).toContain("as soon as its AI model has downloaded");
    during.unmount();
    download.value = null;
    const after = renderStep(step);
    expect(after.container.textContent).not.toContain("as soon as its AI model has downloaded");
  });

  it("the Done step points to Help", () => {
    download.value = null;
    const steps = tourSteps(null, { platform: DESKTOP });
    const { container } = renderStep(steps[steps.length - 1]);
    expect(container.textContent).toContain("Help is in the menu, and the (i) on each page explains it.");
  });
});
