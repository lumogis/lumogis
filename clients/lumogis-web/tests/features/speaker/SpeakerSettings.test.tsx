// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The admin's Speakers section (LUM-907, narrowed by LUM-1120: a speaker has a name and nothing
// else to set, and members have no speaker switches). Playwright is not
// used for what Core computes (the model, sign-in and rooms notes): Vitest covers the rendering,
// the Python tests cover the computation.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import type { HousePublic } from "../../../src/api/house";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { REPAIRS_NOTE } from "../../../src/features/speaker/speakerCopy";
import { AdminSpeakersSection } from "../../../src/features/admin/AdminSpeakersSection";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const admin = { id: "admin1", email: "a@home.lan", role: "admin" as const };

const HOUSE: HousePublic = {
  home_assistant: { configured: true, enabled: true, base_url: "http://ha.lan:8123", updated_at: null, updated_by: null },
  frigate: {
    configured: false, enabled: false, base_url: null, signs_in: false, certificate_pinned: false,
    fingerprint_sha256: null, excluded_cameras: [], needs_attention: false, updated_at: null,
  },
  speakers_model_tools: true,
  speakers_model_reason: null,
  speakers_need_sign_in: false,
  rooms_level: "full",
  speech: { enabled: false, state: null, assistant: null, language: null },
};

const IDENTITY_OFF = {
  voice_source: "none", trial_mode: true, speech_files_kept: null, blockers: [], reason_counts: {}, speakers: [], links: [],
};

function setup(ui: JSX.Element, server: (path: string, method: string, body: unknown) => Response) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "http://localhost").pathname;
    const method = init?.method ?? "GET";
    if (path === "/api/v1/auth/me") return jsonResponse(200, admin);
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (path === "/api/v1/admin/speaker-identity") return jsonResponse(200, IDENTITY_OFF); // speakerIdentity.test.tsx
    calls.push({ method, path, body });
    return server(path, method, body);
  });
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
  render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      {ui}
    </AuthProvider>,
  );
  return calls;
}

describe("speaker settings", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    originalFetch = globalThis.fetch;
    seedSignedInDevice(admin.id);
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  const SPEAKER = {
    satellite_id: "assist_satellite.kitchen",
    area_id: "kitchen",
    label: "Kitchen",
    last_seen: "2026-12-22T10:00:00Z",
  };

  function speakersServer() {
    return (path: string, method: string, body: unknown): Response => {
      if (path.endsWith("/speakers") && method === "GET") return jsonResponse(200, [SPEAKER]);
      if (path.includes("/speakers/") && method === "PUT") return jsonResponse(200, { ...SPEAKER, ...(body as object) });
      if (path.endsWith("/speaker-settings"))
        return jsonResponse(200, { operate_mode: "DO", off_limits_entities: [], always_off_limits: ["every lock"] });
      return jsonResponse(200, []);
    };
  }

  it("W3: a speaker row saves the name only, with no member checkboxes or read-aloud switch", async () => {
    const calls = setup(<AdminSpeakersSection house={HOUSE} />, speakersServer());
    const row = await screen.findByTestId("speaker-row");
    expect(within(row).queryAllByRole("checkbox")).toHaveLength(0);
    expect(within(row).queryByRole("switch")).toBeNull();
    expect(within(row).queryByText(/read aloud/i)).toBeNull();
    expect(within(row).queryByText(/questions/i)).toBeNull();
    const name = within(row).getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Hall");
    await userEvent.click(within(row).getByRole("button", { name: "Save this speaker" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT" && c.path.includes("/speakers/"))).toBe(true));
    expect(calls.find((c) => c.method === "PUT" && c.path.includes("/speakers/"))?.body).toEqual({ label: "Hall" });
    expect(calls.some((c) => c.path === "/api/v1/admin/users")).toBe(false);
  });

  it("W5: the Repairs note is shown under the speaker list", async () => {
    setup(<AdminSpeakersSection house={HOUSE} />, speakersServer());
    const note = await screen.findByTestId("speaker-repairs-note");
    expect(note).toHaveTextContent(REPAIRS_NOTE);
    expect(note).toHaveTextContent("Settings → Repairs");
    const list = screen.getByTestId("speaker-row").closest("ul") as HTMLElement;
    expect(list.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("shows what Core says speakers need", async () => {
    setup(
      <AdminSpeakersSection house={{ ...HOUSE, speakers_need_sign_in: true, speakers_model_reason: "no_local_model", rooms_level: "none" }} />,
      () => jsonResponse(200, []),
    );
    expect(await screen.findByText("Speakers need sign-in to be on.")).toBeInTheDocument();
    expect(screen.getByText(/Speakers need a model on this computer/)).toBeInTheDocument();
    expect(screen.getByText("Rooms: not readable with this Home Assistant user")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Make a token" })).toBeDisabled();
  });

  const NO_TOKEN = /No speaker token works at the moment/;
  const TOKEN = { id: "t1", label: "HA", created_at: "2026-12-22T10:00:00Z", last_used_at: null };

  function tokensAnd(tokens: () => Response, speakers: unknown[] = [SPEAKER]) {
    return (path: string): Response => {
      if (path.endsWith("/speaker-tokens")) return tokens();
      if (path.endsWith("/speakers")) return jsonResponse(200, speakers);
      if (path.endsWith("/speaker-settings"))
        return jsonResponse(200, { operate_mode: "DO", off_limits_entities: [], always_off_limits: ["every lock"] });
      return jsonResponse(200, []);
    };
  }

  it("says that no token works when a speaker is known and there is none", async () => {
    setup(<AdminSpeakersSection house={HOUSE} />, tokensAnd(() => jsonResponse(200, [])));
    expect(await screen.findByText(NO_TOKEN)).toHaveTextContent("Lumogis → Reconfigure");
  });

  it.each([
    ["there is a token", () => jsonResponse(200, [TOKEN]), [SPEAKER]],
    ["no speaker was heard", () => jsonResponse(200, []), []],
    ["the tokens could not be read", () => jsonResponse(500, {}), [SPEAKER]],
  ] as [string, () => Response, unknown[]][])("does not say so when %s", async (_why, tokens, heard) => {
    const calls = setup(<AdminSpeakersSection house={HOUSE} />, tokensAnd(tokens, heard));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/speaker-tokens"))).toBe(true));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/speakers"))).toBe(true));
    if (heard.length) await screen.findByTestId("speaker-row");
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText(NO_TOKEN)).toBeNull();
  });

  it("does not say so while the tokens are still loading", async () => {
    const never = new Promise<Response>(() => {});
    setup(<AdminSpeakersSection house={HOUSE} />, tokensAnd(() => never as unknown as Response));
    await screen.findByTestId("speaker-row");
    expect(screen.queryByText(NO_TOKEN)).toBeNull();
  });

  it("makes a token and shows it once", async () => {
    const calls = setup(<AdminSpeakersSection house={HOUSE} />, (path, method) => {
      if (path.endsWith("/speaker-tokens") && method === "POST")
        return jsonResponse(201, { id: "t1", label: "HA", created_at: "2026-12-22T10:00:00Z", last_used_at: null, token: "lspk_secretvalue" });
      if (path.endsWith("/speaker-settings"))
        return jsonResponse(200, { operate_mode: "DO", off_limits_entities: [], always_off_limits: ["every lock"] });
      return jsonResponse(200, []);
    });
    await userEvent.type(await screen.findByLabelText("Name for this token"), "HA");
    await userEvent.click(screen.getByRole("button", { name: "Make a token" }));
    const once = await screen.findByTestId("speaker-token-once");
    expect(within(once).getByText("lspk_secretvalue")).toBeInTheDocument();
    expect(within(once).getByText("Copy this token now. Lumogis shows it once.")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ label: "HA" });
  });

  it("saves the operate choice and the extra off-limits list, one id per line", async () => {
    const calls = setup(<AdminSpeakersSection house={HOUSE} />, (path, method, body) => {
      if (path.endsWith("/speaker-settings") && method === "PUT")
        return jsonResponse(200, { ...(body as object), always_off_limits: ["every lock"] });
      if (path.endsWith("/speaker-settings"))
        return jsonResponse(200, { operate_mode: "DO", off_limits_entities: ["switch.freezer"], always_off_limits: ["every lock"] });
      return jsonResponse(200, []);
    });
    const area = (await screen.findByLabelText("Also off limits")) as HTMLTextAreaElement;
    await waitFor(() => expect(area.value).toBe("switch.freezer"));
    await userEvent.click(screen.getByRole("switch", { name: "Ask on the phone first" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ operate_mode: "ASK", off_limits_entities: ["switch.freezer"] });
    expect(screen.getByText(/Always off limits: every lock/)).toBeInTheDocument();
  });
});
