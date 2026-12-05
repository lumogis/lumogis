// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { OnboardingModal } from "../../../src/features/onboarding/OnboardingModal";
import type { Platform } from "../../../src/pwa/install/platform";
import { LocationProbe } from "../../helpers/locationProbe";

// The tour reads the model download through React Query; these suites mount no provider.
vi.mock("../../../src/features/setup/useModelDownload", () => ({ useModelDownload: () => null }));

// LUM-988: the phone step reads the device and the address; the suite drives both.
const install = { platform: { os: "desktop", browser: "chrome", standalone: false } as Platform };
vi.mock("../../../src/pwa/install/useInstallState", () => ({
  useInstallState: () => ({ platform: install.platform, canPrompt: false, installed: false, promptInstall: vi.fn() }),
}));
vi.mock("../../../src/pwa/install/usePhoneAddress", () => ({
  usePhoneAddress: () => ({
    status: "ready",
    isPlaceholder: false,
    address: {
      url: null,
      source: null,
      plainAlternative: null,
      plainAlternativeSource: null,
      secureAddress: null,
      lanUnknown: true,
      detectionCannotWork: false,
      hostIsName: false,
    },
    usePlain: false,
    setUsePlain: () => {},
    effectiveUrl: null,
    saveTyped: () => "ok",
    clearTyped: () => {},
    refresh: async () => {},
  }),
}));
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ client: {} }),
  useUser: () => ({ id: "u1", email: "a@b.c", role: "admin" }),
}));

describe("OnboardingModal", () => {
  it("Skip calls onComplete once", async () => {
    const user = userEvent.setup();
    const onComplete = vi.fn().mockResolvedValue(undefined);
    const clear = vi.fn();
    render(
      <MemoryRouter>
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={onComplete}
          completeError={null}
          onClearCompleteError={clear}
        />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: /^skip$/i }));
    expect(onComplete).toHaveBeenCalledTimes(1);
  });

  it("Escape skips (and so persists the dismissal), but a click outside the dialog does not", async () => {
    const user = userEvent.setup();
    const onComplete = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={onComplete}
          completeError={null}
          onClearCompleteError={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.click(document.body);
    expect(onComplete).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1));
  });

  it("shows a completion failure as an alert", () => {
    render(
      <MemoryRouter>
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={vi.fn()}
          completeError="Could not save"
          onClearCompleteError={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Could not save");
  });

  it("Next advances step copy", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={vi.fn()}
          completeError={null}
          onClearCompleteError={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(screen.getByRole("heading", { name: "Welcome" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^next$/i }));
    expect(screen.getByRole("heading", { name: "Add a first document" })).toBeInTheDocument();
  });

  it("invite hint adds Household as first step", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <OnboardingModal
          inviteOnboarding={{ allows_shared: true }}
          onComplete={vi.fn()}
          completeError={null}
          onClearCompleteError={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(screen.getByRole("heading", { name: "Your household" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^next$/i }));
    expect(screen.getByRole("heading", { name: "Welcome" })).toBeInTheDocument();
  });

  // §7a re-review finding. On the success path `busy` clears the moment the
  // PATCH settles, but the gate needs one more macrotask to unmount the modal —
  // so the handoff button is briefly enabled and still on screen. This renders
  // OnboardingModal DIRECTLY, which never self-dismisses, precisely to hold the
  // component in that window and prove the second write is refused.
  it("refuses a second handoff after the first has succeeded", async () => {
    const user = userEvent.setup();
    const onComplete = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={onComplete}
          completeError={null}
          onClearCompleteError={() => {}}
        />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    const handoff = screen.getByRole("button", { name: /Upload a file — this finishes the tour/ });

    await user.click(handoff);
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1));
    // Re-enabled, still mounted — and pressing it again must write nothing.
    expect(handoff).toBeEnabled();
    await user.click(handoff);
    await user.click(handoff);
    expect(onComplete).toHaveBeenCalledTimes(1);
  });

  it("the AI step hands off to AI models and finishes the tour, after the write", async () => {
    const user = userEvent.setup();
    const onComplete = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <LocationProbe stateKeys={["fromOnboarding"]} />
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={onComplete}
          completeError={null}
          onClearCompleteError={() => {}}
        />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    expect(screen.getByRole("heading", { name: "Local or online AI" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Choose local or online AI — this finishes the tour/ }));
    await waitFor(() =>
      expect(screen.getByTestId("location-probe").textContent).toBe("/settings/models"),
    );
    expect(onComplete).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("location-probe").dataset.fromOnboarding).toBe("true");
  });

  it("a failed completion does not navigate from the AI step", async () => {
    const user = userEvent.setup();
    const onComplete = vi.fn().mockRejectedValue(new Error("503"));
    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <LocationProbe stateKeys={["fromOnboarding"]} />
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={onComplete}
          completeError="Could not save"
          onClearCompleteError={() => {}}
        />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    await user.click(screen.getByRole("button", { name: /Choose local or online AI/ }));
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("location-probe").textContent).toBe("/chat");
  });

  // LUM-988 (R8): with no address the phone step offers a handoff to the Phone page.
  async function toPhoneStep(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    expect(screen.getByRole("heading", { name: "Use Lumogis on your phone" })).toBeInTheDocument();
  }

  it("the phone step completes the tour, then goes to the Phone page with the arrival state", async () => {
    const user = userEvent.setup();
    const onComplete = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <LocationProbe stateKeys={["fromOnboarding"]} />
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={onComplete}
          completeError={null}
          onClearCompleteError={() => {}}
        />
      </MemoryRouter>,
    );
    await toPhoneStep(user);
    await user.click(screen.getByRole("button", { name: /Find my computer's address — this finishes the tour/ }));
    await waitFor(() => expect(screen.getByTestId("location-probe").textContent).toBe("/settings/phone"));
    expect(onComplete).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("location-probe").dataset.fromOnboarding).toBe("true");
  });

  it("a failed completion does not navigate from the phone step", async () => {
    const user = userEvent.setup();
    const onComplete = vi.fn().mockRejectedValue(new Error("503"));
    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <LocationProbe stateKeys={["fromOnboarding"]} />
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={onComplete}
          completeError="Could not save"
          onClearCompleteError={() => {}}
        />
      </MemoryRouter>,
    );
    await toPhoneStep(user);
    await user.click(screen.getByRole("button", { name: /Find my computer's address/ }));
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("location-probe").textContent).toBe("/chat");
  });

  it("the step list is fixed when the tour opens: a later 'installed' does not remove the step (R13)", async () => {
    const user = userEvent.setup();
    install.platform = { os: "android", browser: "chrome", standalone: false };
    const props = {
      inviteOnboarding: null,
      onComplete: vi.fn(),
      completeError: null,
      onClearCompleteError: () => {},
    };
    const { rerender } = render(
      <MemoryRouter>
        <OnboardingModal {...props} />
      </MemoryRouter>,
    );
    await toPhoneStep(user);
    install.platform = { os: "android", browser: "chrome", standalone: true };
    rerender(
      <MemoryRouter>
        <OnboardingModal {...props} />
      </MemoryRouter>,
    );
    expect(screen.getByRole("heading", { name: "Use Lumogis on your phone" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Next$/ })).toBeInTheDocument();
    install.platform = { os: "desktop", browser: "chrome", standalone: false };
  });

  it("a tour opened on an installed phone app has no phone step", async () => {
    const user = userEvent.setup();
    install.platform = { os: "ios", browser: "safari", standalone: true };
    render(
      <MemoryRouter>
        <OnboardingModal
          inviteOnboarding={null}
          onComplete={vi.fn()}
          completeError={null}
          onClearCompleteError={() => {}}
        />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    expect(screen.getByRole("heading", { name: "Done" })).toBeInTheDocument();
    install.platform = { os: "desktop", browser: "chrome", standalone: false };
  });
});
