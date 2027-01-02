// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import type { AdminSettingsPrivacy } from "../../../src/api/privacyMode";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { AdminPrivacyModeView } from "../../../src/features/admin/AdminPrivacyModeView";
import { STATUS_COPY } from "../../../src/copy/errors";
import { PrivacyModePanel } from "../../../src/features/admin/PrivacyModePanel";
import { MePrivacyModeView } from "../../../src/features/me/MePrivacyModeView";
import { PRIVACY_NOT_COVERED, privacyWords } from "../../../src/features/admin/privacyWords";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

// LUM-886: this suite mounts a real AuthProvider; mark the device as already reconciled so the
// first-sign-in wipe does not remove the view's own queries.
beforeEach(() => {
  seedSignedInDevice("admin1");
});

const adminUser = { id: "admin1", email: "a@home.lan", role: "admin" as const };

const FOUR = ["local_only", "allow_lookups", "allow_cleaned", "allow_cloud"] as const;

/** Renders the panel with `PUT /settings` answered; returns the bodies it was sent. */
function renderCleaned(initial: Partial<AdminSettingsPrivacy>, turnOnlineAiOn = false): unknown[] {
  const bodies: unknown[] = [];
  const fetchImpl = vi.fn(async (input, init) => {
    if (String(input).includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
    if (init?.method === "PUT") bodies.push(JSON.parse(String(init.body)));
    return jsonResponse(200, {});
  }) as unknown as typeof fetch;
  globalThis.fetch = fetchImpl;
  const store = new AccessTokenStore();
  render(
    <MemoryRouter>
      <AuthProvider client={new ApiClient({ tokens: store, fetchImpl })} tokens={store} skipRefreshOnMount>
        <PrivacyModePanel
          turnOnlineAiOn={turnOnlineAiOn}
          initial={{ privacy_mode: "local_only", privacy_effective: "local_only", privacy_choices: [...FOUR], ...initial }}
        />
      </AuthProvider>
    </MemoryRouter>,
  );
  return bodies;
}

function renderPanel(fetchImpl: typeof fetch) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <PrivacyModePanel
        initial={{
          privacy_mode: "local_only",
          privacy_effective: "local_only",
        }}
      />
    </AuthProvider>,
  );
}

describe("PrivacyModePanel", () => {
  let originalFetch: typeof fetch;

  beforeEach(() => {
    originalFetch = globalThis.fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("renders local-only controls and saves via PUT /settings", async () => {
    const bodies: unknown[] = [];
    const fetchImpl = vi.fn(async (input, init) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/settings") && init?.method === "PUT") {
        bodies.push(JSON.parse(String(init.body)));
        return jsonResponse(200, {
          privacy_mode: "allow_cloud",
          privacy_effective: "allow_cloud",
        });
      }
      return jsonResponse(404, {});
    }) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;

    renderPanel(fetchImpl);
    expect(screen.getByRole("radio", { name: /Local only/i })).toBeTruthy();

    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: /Online AI allowed/i }));
    await user.click(screen.getByRole("button", { name: "Save privacy settings" }));

    await waitFor(() => expect(bodies.length).toBe(1));
    expect(bodies[0]).toMatchObject({ privacy_mode: "allow_cloud" });
  });

  it("a successful save invalidates the caller's own privacy query (LUM-881)", async () => {
    // The model-picker hint reads ["me","privacy-mode"]; without this its wording
    // would stay on the old policy until the next full page load.
    let meCalls = 0;
    const fetchImpl = vi.fn(async (input, init) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/api/v1/me/privacy-mode")) {
        meCalls += 1;
        return jsonResponse(200, {
          instance: { privacy_mode: "local_only", privacy_effective: "local_only" },
          user_restriction: "inherit",
          privacy_effective: "local_only",
          choices: ["local_only"],
        });
      }
      if (u.includes("/settings") && init?.method === "PUT") {
        return jsonResponse(200, {
          privacy_mode: "allow_cloud",
          privacy_effective: "allow_cloud",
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
        <PrivacyModePanel
          initial={{ privacy_mode: "local_only", privacy_effective: "local_only" }}
        />
      </AuthProvider>,
    );
    await waitFor(() => expect(meCalls).toBe(1));

    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: /Online AI allowed/i }));
    await user.click(screen.getByRole("button", { name: "Save privacy settings" }));

    await waitFor(() => expect(meCalls).toBe(2));
  });

  it("names the privacy-level radio group (LUM-852)", async () => {
    const fetchImpl = vi.fn(async (input) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      return jsonResponse(404, {});
    }) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;

    renderPanel(fetchImpl);

    expect(await screen.findByRole("radiogroup", { name: "Household privacy level" })).toBeInTheDocument();
  });

  it("shows a failed save as an inline error and no toast-only message", async () => {
    const fetchImpl = vi.fn(async (input, init) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/settings") && init?.method === "PUT") return jsonResponse(500, { detail: "nope" });
      return jsonResponse(404, {});
    }) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;

    renderPanel(fetchImpl);
    await userEvent.click(screen.getByRole("button", { name: "Save privacy settings" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(`Lumogis couldn't save the privacy settings. ${STATUS_COPY.server}`);
    // The raw server text is for admins, in the collapsed details.
    await userEvent.click(within(await screen.findByTestId("error-details")).getByText("Details for whoever looks after Lumogis"));
    expect(await screen.findByText(/nope/)).toBeInTheDocument();
  });

  it("offers the three levels with what each allows, and no lock", () => {
    const fetchImpl = vi.fn(async () => jsonResponse(404, {})) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;
    renderPanel(fetchImpl);
    expect(screen.getAllByRole("radio").map((r) => r.getAttribute("aria-checked") ?? "")).toHaveLength(3);
    expect(screen.getByRole("radio", { name: /^Local only/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /^Local AI \+ online lookups/ })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /^Online AI allowed/ })).toBeInTheDocument();
    expect(screen.getByText("Nothing you ask leaves this computer.")).toBeInTheDocument();
    expect(screen.getByText(/such as web search when an admin turns it on, price checks you ask for in chat/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/lock/i);
    expect(document.body.textContent).not.toMatch(/local_only|allow_lookups|allow_cloud/);
  });

  it("shows four levels in order when Core offers the cleaned one (LUM-1125)", () => {
    renderCleaned({});
    const radios = screen.getAllByRole("radio");
    expect(radios).toHaveLength(4);
    FOUR.forEach((level, i) => expect(radios[i]).toHaveAccessibleName(new RegExp(`^${privacyWords(level).replace("+", "\\+")}`)));
    expect(screen.getByRole("radio", { name: /^Local only/ })).toBeChecked();
    expect(screen.queryByTestId("cleaned-level-offer")).not.toBeInTheDocument();
  });

  it("selects the cleaned level, unsaved, for an admin who came to turn online AI on", async () => {
    const bodies = renderCleaned({ privacy_mode: "allow_lookups", privacy_text_cleaner: "on" }, true);
    expect(screen.getByRole("radio", { name: /^Online AI, cleaned/ })).toBeChecked();
    expect(bodies).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Save privacy settings" }));
    await waitFor(() => expect(bodies).toEqual([{ privacy_mode: "allow_cleaned" }]));
  });

  it("keeps the current level selected when online AI is already allowed or the cleaned level is not offered", () => {
    renderCleaned({ privacy_mode: "allow_cloud", privacy_text_cleaner: "on" }, true);
    expect(screen.getByRole("radio", { name: /^Online AI allowed/ })).toBeChecked();
    cleanup();
    renderCleaned({ privacy_choices: ["local_only", "allow_lookups", "allow_cloud"], privacy_text_cleaner: "on" }, true);
    expect(screen.getAllByRole("radio")).toHaveLength(3);
    expect(screen.getByRole("radio", { name: /^Local only/ })).toBeChecked();
  });

  it.each(["off", "low_memory", null, undefined] as const)(
    "does not select the cleaned level for that admin with the text cleaner %s",
    (state) => {
      renderCleaned({ privacy_text_cleaner: state }, true);
      expect(screen.getByRole("radio", { name: /^Local only/ })).toBeChecked();
    },
  );

  it.each([
    ["Use Online AI, cleaned", "allow_cleaned"],
    ["Keep Online AI allowed", "allow_cloud"],
  ])("the offer's %s saves %s and selects it", async (button, level) => {
    const bodies = renderCleaned({ privacy_mode: "allow_cloud", privacy_cleaned_offer: true });
    await userEvent.click(within(screen.getByTestId("cleaned-level-offer")).getByRole("button", { name: button }));
    await waitFor(() => expect(bodies).toEqual([{ privacy_mode: level }]));
    await waitFor(() => expect(document.getElementById(`privacy-level-${level}`)).toBeChecked());
  });

  it("says why nothing can go online while the text cleaner is off or can't run (LUM-1128)", () => {
    renderCleaned({ privacy_text_cleaner: "off", privacy_mode: "allow_cloud", privacy_cleaned_offer: true });
    const note = screen.getByTestId("cleaner-note");
    expect(note).toHaveTextContent("The text cleaner is off, so no question can go online this way yet. Turn it on in Text cleaner.");
    expect(within(note).getByRole("link", { name: "Text cleaner" })).toHaveAttribute("href", "/settings/text-cleaner");
    const offer = screen.getByTestId("cleaned-level-offer");
    expect(offer).toHaveTextContent("Questions nobody checked then no longer go online.");
    expect(offer).toHaveTextContent("It needs the text cleaner, which is off.");
    cleanup();
    renderCleaned({ privacy_text_cleaner: "low_memory" });
    expect(screen.getByTestId("cleaner-note")).toHaveTextContent("too little memory for the text cleaner");
    expect(within(screen.getByTestId("cleaner-note")).queryByRole("link")).toBeNull();
  });

  it.each(["on", null, undefined] as const)("shows no cleaner note at %s", (state) => {
    renderCleaned({ privacy_text_cleaner: state });
    expect(screen.queryByTestId("cleaner-note")).toBeNull();
    expect(screen.getByRole("link", { name: "What is hidden, and what hiding can't do" })).toHaveAttribute(
      "href",
      expect.stringMatching(/docs\/guides\/online-ai-cleaned\.md$/),
    );
  });

  it("says what the levels do not cover", () => {
    const fetchImpl = vi.fn(async () => jsonResponse(404, {})) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;
    renderPanel(fetchImpl);
    expect(screen.getByText(PRIVACY_NOT_COVERED)).toBeInTheDocument();
  });

  it("saves the middle level as exactly { privacy_mode: allow_lookups }", async () => {
    const bodies: unknown[] = [];
    const fetchImpl = vi.fn(async (input, init) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/settings") && init?.method === "PUT") {
        bodies.push(JSON.parse(String(init.body)));
        return jsonResponse(200, { privacy_mode: "allow_lookups", privacy_effective: "allow_lookups" });
      }
      return jsonResponse(404, {});
    }) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;
    renderPanel(fetchImpl);
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: /^Local AI \+ online lookups/ }));
    await user.click(screen.getByRole("button", { name: "Save privacy settings" }));
    await waitFor(() => expect(bodies).toEqual([{ privacy_mode: "allow_lookups" }]));
  });

  it("privacyWords gives four words and reads anything else as Local only", () => {
    expect(privacyWords("local_only")).toBe("Local only");
    expect(privacyWords("allow_lookups")).toBe("Local AI + online lookups");
    expect(privacyWords("allow_cleaned")).toBe("Online AI, cleaned");
    expect(privacyWords("allow_cloud")).toBe("Online AI allowed");
    expect(privacyWords("bogus")).toBe("Local only");
  });

  it("says that files and photos attached in a chat, earlier ones included, reach an online model (LUM-1017)", () => {
    const fetchImpl = vi.fn(async () => jsonResponse(404, {})) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;
    renderPanel(fetchImpl);
    expect(
      screen.getByText(/files and photos attached in a chat, including earlier ones in that chat/),
    ).toBeInTheDocument();
  });
});

describe("AdminPrivacyModeView", () => {
  let originalFetch: typeof fetch;

  beforeEach(() => {
    originalFetch = globalThis.fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("adds no page title of its own (the Settings page header owns it)", async () => {
    const fetchImpl = vi.fn(async (input) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/settings")) {
        return jsonResponse(200, {
          privacy_mode: "local_only",
          privacy_effective: "local_only",
        });
      }
      return jsonResponse(404, {});
    }) as unknown as typeof fetch;
    globalThis.fetch = fetchImpl;

    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl });
    render(
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <AdminPrivacyModeView />
      </AuthProvider>,
    );

    expect(await screen.findByRole("radio", { name: /Local only/i })).toBeTruthy();
    expect(screen.queryAllByRole("heading", { level: 1 })).toHaveLength(0);
    expect(screen.queryAllByRole("heading", { name: "Privacy" })).toHaveLength(0);
  });
});
