// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-908 — Settings → Apps → Home Assistant. The server computes every verdict; these tests
// only check that the page shows what it is given, never prefills a secret, posts the
// fingerprint the admin saw, and says so when an exclusion hides nothing.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { FrigatePublic, HomeAssistantPublic, HomeAssistantSpeech, HousePublic, HouseTestResult } from "../../../src/api/house";
import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { AdminHouseView } from "../../../src/features/admin/AdminHouseView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const adminUser = { id: "admin1", email: "a@home.lan", role: "admin" as const };
const BASE = "/api/v1/admin/house";

const HA_OFF: HomeAssistantPublic = { configured: false, enabled: false, base_url: null, updated_at: null, updated_by: null };
const FR_OFF: FrigatePublic = {
  configured: false,
  enabled: false,
  base_url: null,
  signs_in: false,
  certificate_pinned: false,
  fingerprint_sha256: null,
  excluded_cameras: [],
  needs_attention: false,
  updated_at: null,
};

const NO_SPEECH: HomeAssistantSpeech = { enabled: false, state: null, assistant: null, language: null };

function house(
  over: { ha?: Partial<HomeAssistantPublic>; fr?: Partial<FrigatePublic>; speech?: Partial<HomeAssistantSpeech> } = {},
): HousePublic {
  return {
    home_assistant: { ...HA_OFF, ...over.ha },
    frigate: { ...FR_OFF, ...over.fr },
    speakers_model_tools: true,
    speakers_model_reason: null,
    speakers_need_sign_in: false,
    rooms_level: null,
    speech: { ...NO_SPEECH, ...over.speech },
  };
}

function verdict(over: Partial<HouseTestResult>): HouseTestResult {
  return {
    ok: true,
    code: "verified",
    detail: "Connected.",
    admin_token: false,
    fingerprint_sha256: null,
    version: null,
    time_zone: null,
    known_cameras: null,
    known_cameras_source: null,
    ...over,
  };
}

type Call = { method: string; path: string; body: unknown };

function serve(state: () => HousePublic, replies: Record<string, () => Response> = {}) {
  const calls: Call[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = new URL(String(input), "http://localhost").pathname;
    calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (path === "/api/v1/auth/me") return jsonResponse(200, adminUser);
    if (path === BASE && method === "GET") return jsonResponse(200, state());
    const r = replies[`${method} ${path}`];
    return r ? r() : jsonResponse(404, {});
  }) as unknown as typeof fetch;
  globalThis.fetch = fetchImpl;
  return { calls };
}

function renderView() {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: globalThis.fetch });
  render(
    <MemoryRouter>
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <AdminHouseView />
      </AuthProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.restoreAllMocks();
  seedSignedInDevice("admin1");
});

describe("AdminHouseView (LUM-908)", () => {
  it("renders both cards and the excluded-cameras sentence, and shows no device or event", async () => {
    serve(() => house());
    renderView();
    expect(await screen.findByTestId("house-ha-card")).toBeInTheDocument();
    expect(screen.getByTestId("house-frigate-card")).toBeInTheDocument();
    expect(screen.getByTestId("house-excluded-help")).toHaveTextContent(
      "Anything in Home Assistant whose name starts with an excluded camera's name is hidden too",
    );
    expect(screen.getByTestId("house-answers-note")).toHaveTextContent("Under Auto");
    expect(screen.queryByText(/lock\.|binary_sensor|switch\./)).toBeNull();
  });

  it("never prefills the token or the password, and keeps them blank after a load", async () => {
    serve(() =>
      house({
        ha: { configured: true, enabled: true, base_url: "http://10.0.0.5:8123" },
        fr: { configured: true, enabled: true, base_url: "http://10.0.0.6:5000", signs_in: true },
      }),
    );
    renderView();
    const token = (await screen.findByLabelText("Access token")) as HTMLInputElement;
    expect(token.value).toBe("");
    expect(token.placeholder).toContain("leave blank to keep");
    expect((screen.getByLabelText("Password") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Address", { selector: "#house-ha-url" }) as HTMLInputElement).value).toBe(
      "http://10.0.0.5:8123",
    );
  });

  it("saves the address and token, and omits an empty token to keep the stored one", async () => {
    const { calls } = serve(() => house({ ha: { configured: true, enabled: true, base_url: "http://10.0.0.5:8123" } }), {
      "PUT /api/v1/admin/house/home-assistant": () => jsonResponse(200, house()),
    });
    renderView();
    await screen.findByTestId("house-ha-card");
    await waitFor(() =>
      expect((screen.getByLabelText("Address", { selector: "#house-ha-url" }) as HTMLInputElement).value).toBe(
        "http://10.0.0.5:8123",
      ),
    );
    fireEvent.click(screen.getByTestId("house-ha-save"));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(calls.find((c) => c.method === "PUT")!.body).toEqual({ base_url: "http://10.0.0.5:8123" });
  });

  it("warns on an administrator's token only when the server says so", async () => {
    serve(() => house({ ha: { configured: true, enabled: true, base_url: "http://10.0.0.5:8123" } }), {
      "POST /api/v1/admin/house/home-assistant/test": () => jsonResponse(200, verdict({ admin_token: true, time_zone: "Asia/Kolkata" })),
    });
    renderView();
    fireEvent.click(await screen.findByTestId("house-ha-test"));
    expect(await screen.findByTestId("house-admin-token-warning")).toHaveTextContent("dedicated non-admin user");
    expect(screen.getByTestId("house-verdict")).toHaveTextContent("Time zone Asia/Kolkata");
  });

  it("shows a refused sign-in as the server worded it", async () => {
    serve(() => house({ ha: { configured: true, enabled: true, base_url: "http://10.0.0.5:8123" } }), {
      "POST /api/v1/admin/house/home-assistant/test": () =>
        jsonResponse(200, verdict({ ok: false, code: "auth_failed", detail: "It refused the saved sign-in." })),
    });
    renderView();
    fireEvent.click(await screen.findByTestId("house-ha-test"));
    expect(await screen.findByTestId("house-verdict")).toHaveTextContent("It refused the saved sign-in.");
    expect(screen.queryByTestId("house-admin-token-warning")).toBeNull();
  });

  it("the on/off switch calls PUT …/enabled", async () => {
    const { calls } = serve(() => house({ ha: { configured: true, enabled: true, base_url: "http://10.0.0.5:8123" } }), {
      "PUT /api/v1/admin/house/home-assistant/enabled": () =>
        jsonResponse(200, house({ ha: { configured: true, enabled: false, base_url: "http://10.0.0.5:8123" } })),
    });
    renderView();
    fireEvent.click(await screen.findByRole("switch", { name: "Home Assistant on or off" }));
    await waitFor(() =>
      expect(calls.find((c) => c.path.endsWith("/home-assistant/enabled"))?.body).toEqual({ enabled: false }),
    );
  });

  it("warns when Frigate has no sign-in", async () => {
    serve(() => house({ fr: { configured: true, enabled: true, base_url: "http://10.0.0.6:5000", signs_in: false } }));
    renderView();
    expect(await screen.findByTestId("house-no-signin-warning")).toHaveTextContent("anyone on your home network");
  });

  it("shows the fingerprint from a certificate_unconfirmed verdict and posts exactly that", async () => {
    const fp = "ab".repeat(32);
    const { calls } = serve(() => house({ fr: { configured: true, enabled: true, base_url: "https://10.0.0.6:8971", signs_in: true } }), {
      "POST /api/v1/admin/house/frigate/test": () =>
        jsonResponse(200, verdict({ ok: false, code: "certificate_unconfirmed", detail: "Unknown certificate.", fingerprint_sha256: fp })),
      "POST /api/v1/admin/house/frigate/certificate": () =>
        jsonResponse(200, house({ fr: { configured: true, enabled: true, certificate_pinned: true, fingerprint_sha256: fp } })),
    });
    renderView();
    fireEvent.click(await screen.findByTestId("house-fr-test"));
    const dialog = await screen.findByTestId("house-cert-dialog");
    expect(within(dialog).getByTestId("house-cert-fingerprint")).toHaveTextContent(fp);
    fireEvent.click(within(dialog).getByRole("button", { name: "Confirm this certificate" }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/frigate/certificate"))).toBe(true));
    expect(calls.find((c) => c.path.endsWith("/frigate/certificate"))!.body).toEqual({ fingerprint_sha256: fp });
  });

  it("offers the known cameras as checkboxes, warns that an unknown saved name hides nothing, and counts", async () => {
    serve(() => house({ fr: { configured: true, enabled: true, base_url: "http://10.0.0.6:5000", signs_in: true, excluded_cameras: ["bedroom", "Bedroom_cam"] } }), {
      "POST /api/v1/admin/house/frigate/test": () =>
        jsonResponse(200, verdict({ version: "0.16.0", known_cameras: ["bedroom", "driveway", "front_door"], known_cameras_source: "config" })),
    });
    renderView();
    fireEvent.click(await screen.findByTestId("house-fr-test"));
    expect(await screen.findByTestId("house-unknown-camera")).toHaveTextContent(
      "No camera called “Bedroom_cam” on Frigate — this exclusion hides nothing.",
    );
    expect(screen.getByTestId("house-excluded-summary")).toHaveTextContent("1 camera excluded, 2 readable.");
    expect(screen.getByRole("checkbox", { name: "driveway" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "bedroom" })).toBeChecked();
  });

  it("shows one checkbox for a camera saved in another case, and unticking removes it", async () => {
    serve(() => house({ fr: { configured: true, enabled: true, base_url: "http://10.0.0.6:5000", signs_in: true, excluded_cameras: ["Driveway"] } }), {
      "POST /api/v1/admin/house/frigate/test": () =>
        jsonResponse(200, verdict({ version: "0.16.0", known_cameras: ["driveway"], known_cameras_source: "config" })),
    });
    renderView();
    fireEvent.click(await screen.findByTestId("house-fr-test"));
    const box = await screen.findByRole("checkbox", { name: "driveway" });
    expect(screen.getAllByRole("checkbox", { name: /driveway/i })).toHaveLength(1);
    expect(box).toBeChecked();
    fireEvent.click(box);
    expect(box).not.toBeChecked();
  });

  it("says when the pinned certificate no longer matches", async () => {
    serve(() => house({ fr: { configured: true, enabled: true, base_url: "https://10.0.0.6:8971", signs_in: true, certificate_pinned: true, needs_attention: true } }));
    renderView();
    expect(await screen.findByTestId("house-cert-attention")).toHaveTextContent("no longer matches");
  });

  const oldFp = "ab".repeat(32);
  const newFp = "cd".repeat(32);
  const pinnedHouse = () =>
    house({
      fr: { configured: true, enabled: true, base_url: "https://10.0.0.6:8971", signs_in: true, certificate_pinned: true, fingerprint_sha256: oldFp, needs_attention: true },
    });
  const changed = (fp: string | null) =>
    jsonResponse(200, verdict({ ok: false, code: "certificate_changed", detail: "The certificate has changed.", fingerprint_sha256: fp }));
  const confirms = (calls: Call[]) => calls.filter((c) => c.path.endsWith("/frigate/certificate"));

  it("offers a changed certificate with both fingerprints, and confirms only the new one", async () => {
    const { calls } = serve(pinnedHouse, {
      "POST /api/v1/admin/house/frigate/test": () => changed(newFp),
      "POST /api/v1/admin/house/frigate/certificate": () => jsonResponse(200, house()),
    });
    renderView();
    fireEvent.click(await screen.findByTestId("house-fr-test"));
    const dialog = await screen.findByRole("alertdialog", { name: "Trust the new certificate?" });
    expect(dialog).toHaveTextContent("different from the one you confirmed before");
    expect(dialog).toHaveTextContent("Another device could be answering in its place");
    expect(within(dialog).getByLabelText("Confirmed before")).toHaveTextContent(oldFp);
    expect(within(dialog).getByLabelText("New certificate")).toHaveTextContent(newFp);
    expect(confirms(calls)).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: "Confirm this certificate" }));
    await waitFor(() => expect(confirms(calls)).toHaveLength(1));
    expect(confirms(calls)[0].body).toEqual({ fingerprint_sha256: newFp });
  });

  it("posts nothing on cancel, and the button opens the changed certificate again", async () => {
    const { calls } = serve(pinnedHouse, { "POST /api/v1/admin/house/frigate/test": () => changed(newFp) });
    renderView();
    fireEvent.click(await screen.findByTestId("house-fr-test"));
    fireEvent.click(within(await screen.findByTestId("house-cert-dialog")).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByTestId("house-cert-dialog")).toBeNull());
    fireEvent.click(screen.getByTestId("house-cert-review"));
    expect(await screen.findByTestId("house-cert-dialog")).toHaveTextContent(newFp);
    expect(confirms(calls)).toHaveLength(0);
  });

  it("after a refused confirm, Test again offers the certificate the server shows now", async () => {
    let shown = newFp;
    const later = "ef".repeat(32);
    serve(pinnedHouse, {
      "POST /api/v1/admin/house/frigate/test": () => changed(shown),
      "POST /api/v1/admin/house/frigate/certificate": () => jsonResponse(409, { detail: { code: "certificate_changed" } }),
    });
    renderView();
    fireEvent.click(await screen.findByTestId("house-fr-test"));
    fireEvent.click(within(await screen.findByTestId("house-cert-dialog")).getByRole("button", { name: "Confirm this certificate" }));
    expect(await screen.findByText(/The server now shows a different certificate/)).toBeInTheDocument();
    shown = later;
    fireEvent.click(screen.getByTestId("house-fr-test"));
    expect(await screen.findByTestId("house-cert-dialog")).toHaveTextContent(later);
    expect(screen.queryByText(/The server now shows a different certificate/)).toBeNull();
  });

  it("offers no review for a changed certificate without a fingerprint", async () => {
    serve(pinnedHouse, { "POST /api/v1/admin/house/frigate/test": () => changed(null) });
    renderView();
    fireEvent.click(await screen.findByTestId("house-fr-test"));
    expect(await screen.findByTestId("house-verdict")).toHaveTextContent("The certificate has changed.");
    expect(screen.queryByTestId("house-cert-review")).toBeNull();
    expect(screen.queryByTestId("house-cert-dialog")).toBeNull();
  });
});

describe("AdminHouseView Talk section (LUM-1216)", () => {
  const CONNECTED = { configured: true, enabled: true, base_url: "http://10.0.0.5:8123" };
  const SWITCH = "Talk uses Home Assistant's speech recognition";

  it("is hidden until Home Assistant is connected", async () => {
    serve(() => house());
    renderView();
    await screen.findByTestId("house-ha-card");
    expect(screen.queryByRole("heading", { name: "Talk" })).toBeNull();
    expect(screen.queryByRole("switch", { name: SWITCH })).toBeNull();
  });

  it.each([
    [{ state: "ready", enabled: true, assistant: "Helper", language: "de" }, "Uses the recognition of your assistant “Helper”, in German."],
    [{ state: "ready", enabled: true, assistant: "Helper", language: "en_US" }, "in en_US."],
    [{ state: "ready", enabled: false, assistant: "Helper", language: "de" }, "Available: the recognition of your assistant “Helper”."],
    [{ state: "none" }, "None of your Home Assistant assistants has speech recognition Lumogis can use."],
    [{ state: "online_only" }, "Your assistants use an online service, so Lumogis doesn't send recordings there."],
    [{ state: "remote" }, "Your Home Assistant address isn't on your home network, so Lumogis doesn't send recordings there."],
    [{ state: "other_language", enabled: true, assistant: "Helper", language: "de" }, "Your assistant “Helper” listens in German, but speech-to-text on this Lumogis server is set to another language. Lumogis's own model is used."],
    [{ state: "stt_off" }, "Speech-to-text is off on this Lumogis server."],
    [{ state: "unreadable" }, "Lumogis couldn't read your Home Assistant assistants."],
    [{ state: "paused" }, "Home Assistant didn't answer just now. Lumogis's own model is used."],
  ] as [Partial<HomeAssistantSpeech>, string][])("says what is used for %o", async (speech, line) => {
    serve(() => house({ ha: CONNECTED, speech }));
    renderView();
    expect(await screen.findByTestId("house-speech-status")).toHaveTextContent(line);
  });

  it("has no status line while Home Assistant is off", async () => {
    serve(() => house({ ha: { ...CONNECTED, enabled: false } }));
    renderView();
    expect(await screen.findByRole("switch", { name: SWITCH })).not.toBeChecked();
    expect(screen.queryByTestId("house-speech-status")).toBeNull();
  });

  it("switching it on sends the PUT and shows the answer", async () => {
    const { calls } = serve(() => house({ ha: CONNECTED, speech: { state: "ready", assistant: "Helper", language: "en" } }), {
      "PUT /api/v1/admin/house/home-assistant/speech": () =>
        jsonResponse(200, house({ ha: CONNECTED, speech: { enabled: true, state: "ready", assistant: "Helper", language: "en" } })),
    });
    renderView();
    fireEvent.click(await screen.findByRole("switch", { name: SWITCH }));
    expect(await screen.findByText(/Uses the recognition of your assistant/)).toHaveTextContent("in English.");
    expect(calls.find((c) => c.path.endsWith("/home-assistant/speech"))?.body).toEqual({ enabled: true });
  });

  it("shows an error when the switch is refused", async () => {
    serve(() => house({ ha: CONNECTED }), {
      "PUT /api/v1/admin/house/home-assistant/speech": () => jsonResponse(404, { detail: { code: "not_configured" } }),
    });
    renderView();
    fireEvent.click(await screen.findByRole("switch", { name: SWITCH }));
    expect(await screen.findByText(/Save the address first/)).toBeInTheDocument();
  });
});
