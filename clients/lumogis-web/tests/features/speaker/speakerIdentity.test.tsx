// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Speakers that know who is asking (LUM-1111): the member's page and the admin's part. Core decides
// what is missing and who is recognised (Python tests); this covers what is shown and what is sent.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import type { SpeakerIdentity, SpeakerIdentityAdmin, SpeakerLogRow } from "../../../src/api/speakerIdentity";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { AdminSpeakerIdentity } from "../../../src/features/admin/AdminSpeakerIdentity";
import { BLOCKERS, CODES, houseReasonWords, REASONS, reasonWords, TRIAL_SAYS_NOTHING } from "../../../src/features/speaker/identityCopy";
import { MeSpeakersView } from "../../../src/features/speaker/MeSpeakersView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const user = { id: "anna", email: "anna@home.lan", role: "admin" as const };
type Call = { method: string; path: string; body: unknown };
type Server = (method: string, path: string, body: unknown) => Response | undefined;

const ME: SpeakerIdentity = {
  linked: true, person_name: "Anna", phone_name: "Anna's phone", voiceprint_name: "Anna's voice", enabled: true, notify: true,
  voiceprint_confirmed: true, voiceprint_changed: false, house_live: false, trial_started_at: "2026-12-20T08:00:00Z",
  trial_failed: false, live_since: null, owner_tests: { O2: true, O3: false, O5: false, O6: false }, test_window: null,
  test_window_until: null, blockers: ["trial_days", "reviewed_rows"],
  spoken_test_blockers: ["trial_days", "reviewed_rows"],
};
const ROW: SpeakerLogRow = {
  id: 7, at: "2026-12-22T10:00:00Z", speaker: "Kitchen", decision: "identified", reason: "identified", score: 0.78, runner_up: 0.41,
  speech_seconds: 2.6, phone_area_match: true, phone_distance_m: 1.8, live: false, test_run: false, review: null,
};
const HOUSE: SpeakerIdentityAdmin = {
  voice_source: "voxprint", trial_mode: true, speech_files_kept: false, blockers: [], reason_counts: { identified: 4, "voice_error:too_short": 2 },
  speakers: [{ satellite_id: "assist_satellite.kitchen", label: "Kitchen", personal_answers: true, tested_at: null }],
  links: [
    { user_id: "anna", name: "Anna", ha_person_entity: null, presence_entity: null, voiceprint_entity: null },
    { user_id: "ben", name: "Ben", ha_person_entity: "person.ben", presence_entity: "sensor.b", voiceprint_entity: "sensor.bv" },
  ],
};

function show(ui: JSX.Element, server: Server): Call[] {
  const calls: Call[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    if (url.pathname === "/api/v1/auth/me") return jsonResponse(200, user);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    const path = url.pathname.replace("/api/v1/", "") + url.search;
    calls.push({ method, path, body });
    return server(method, path, body) ?? jsonResponse(404, {});
  });
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
  render(
    <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
      {ui}
    </AuthProvider>,
  );
  return calls;
}

const member = (me: Partial<SpeakerIdentity>, rows: SpeakerLogRow[] = [], more?: Server) =>
  show(<MeSpeakersView />, (method, path, body) => {
    const own = more?.(method, path, body);
    if (own) return own;
    if (path.startsWith("me/speaker-identity/log?")) return jsonResponse(200, rows);
    if (path.startsWith("me/speaker-identity")) return jsonResponse(200, { ...ME, ...me });
    return undefined;
  });
const sent = (calls: Call[]) => calls.filter((c) => c.method !== "GET");

beforeEach(() => seedSignedInDevice(user.id));

describe("the member's page", () => {
  it("says an admin has to link them first, and offers nothing else", async () => {
    member({ linked: false });
    expect(await screen.findByText(/An admin has to link you/)).toBeInTheDocument();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("cannot be turned on before the voiceprint is confirmed; confirming does not turn it on", async () => {
    const calls = member({ enabled: false, voiceprint_confirmed: false });
    expect(await screen.findByRole("switch", { name: /answer my own questions/ })).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(screen.getByRole("button", { name: "Yes, this is me" }));
    await waitFor(() => expect(sent(calls)).toHaveLength(1));
    expect(sent(calls)[0]!.body).toEqual({ enabled: false, notify: true, confirm_voiceprint: true, owner_tests: {} });
    expect(screen.queryByTestId("speaker-trial")).toBeNull();
  });

  it("asks again when the voiceprint changed", async () => {
    member({ voiceprint_changed: true });
    expect(await screen.findByText(/Your voiceprint has changed/)).toBeInTheDocument();
  });

  it("still loads when Home Assistant can't be read", async () => {
    member({ person_name: null, phone_name: null, voiceprint_name: null });
    expect(await screen.findAllByText("Can't be read right now")).toHaveLength(3);
  });

  it("lists what is left and keeps Start off until nothing is", async () => {
    member({});
    const left = await screen.findByRole("region", { name: "Left to do" });
    expect(within(left).getAllByRole("listitem").map((l) => l.textContent)).toEqual([BLOCKERS.trial_days, BLOCKERS.reviewed_rows]);
    expect(screen.getByRole("button", { name: "Start speaking my answers" })).toBeDisabled();
  });

  it("starts when everything is done, and shows Core's refusal", async () => {
    const calls = member({ blockers: [] }, [], (method, path) =>
      method === "POST" && path.endsWith("/go-live")
        ? jsonResponse(409, { detail: { code: "not_ready", blockers: ["unreviewed_rows"] } })
        : undefined,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Start speaking my answers" }));
    expect(await screen.findByText(new RegExp(CODES.not_ready!.slice(0, 30)))).toBeInTheDocument();
    expect(sent(calls).map((c) => c.path)).toEqual(["me/speaker-identity/go-live"]);
  });

  it("ticks one test without touching the others", async () => {
    const calls = member({});
    await userEvent.click(await screen.findByRole("checkbox", { name: /Test 2/ }));
    await waitFor(() => expect(sent(calls)).toHaveLength(1));
    expect(sent(calls)[0]!.body).toEqual({ enabled: true, notify: true, confirm_voiceprint: false, owner_tests: { O3: true } });
  });

  it("opens each test window and says how long it runs", async () => {
    const calls = member({ test_window: "recording", test_window_until: "2026-12-23T10:30:00Z" });
    expect(await screen.findByText(/The recording test runs until/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Start the recording test/ }));
    await waitFor(() => expect(sent(calls)[0]).toMatchObject({ path: "me/speaker-identity/test-window", body: { kind: "recording" } }));
  });

  it("says what stops the spoken test while tests 3 and 4 are left, and keeps its button off", async () => {
    member({ blockers: ["test_O5", "test_O6"], spoken_test_blockers: ["house_trial"] });
    const left = await screen.findByRole("region", { name: "Left to do" });
    expect(within(left).getByText(BLOCKERS.house_trial!)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Start the spoken test/ })).toBeDisabled();
  });

  it("does not say speakers are silent during the spoken test", async () => {
    member({ house_live: true, test_window: "live", test_window_until: "2026-12-23T10:30:00Z", spoken_test_blockers: [] });
    expect(await screen.findByText(/The spoken test runs until/)).toBeInTheDocument();
    expect(screen.queryByText(TRIAL_SAYS_NOTHING)).toBeNull();
  });

  it("drops an old error once the next change works", async () => {
    member({ blockers: [], spoken_test_blockers: [] }, [], (method, path) =>
      method === "POST" && path.endsWith("/go-live") ? jsonResponse(409, { detail: { code: "not_ready" } }) : undefined,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Start speaking my answers" }));
    const refusal = await screen.findByText(new RegExp(CODES.not_ready!.slice(0, 30)));
    await userEvent.click(screen.getByRole("checkbox", { name: /Test 2/ }));
    await waitFor(() => expect(refusal).not.toBeInTheDocument());
  });

  it("does not claim to speak while the household is still in its trial", async () => {
    member({ live_since: "2026-12-22T08:00:00Z", house_live: false, blockers: [] });
    expect(await screen.findByText(/An admin has to end the household's trial/)).toBeInTheDocument();
    expect(screen.queryByText(/Speakers answer your own questions since/)).toBeNull();
  });

  it("asks before starting the two weeks again", async () => {
    const calls = member({});
    await userEvent.click(await screen.findByRole("button", { name: "Start the two weeks again" }));
    expect(sent(calls)).toHaveLength(0);
    await waitFor(async () => {
      await userEvent.click(screen.getByRole("button", { name: "Start again" }));
      expect(sent(calls).map((c) => c.path)).toEqual(["me/speaker-identity/trial/restart"]);
    });
  });
});

describe("the member's log", () => {
  it("shows the signals and takes a verdict; Test only for a recording test", async () => {
    const calls = member({}, [ROW, { ...ROW, id: 6, test_run: true, reason: "phone_elsewhere", decision: "not_identified" }]);
    const rows = await screen.findAllByTestId("speaker-log-row");
    expect(rows[0]).toHaveTextContent("Recognised as you · Kitchen");
    expect(rows[0]).toHaveTextContent("voice 0.78, next 0.41 · phone 1.8 m away");
    expect(within(rows[0]!).queryByRole("button", { name: "A test" })).toBeNull();
    expect(rows[1]).toHaveTextContent("Your phone was in another room");
    await userEvent.click(within(rows[1]!).getByRole("button", { name: "A test" }));
    await waitFor(() => expect(sent(calls)[0]).toMatchObject({ path: "me/speaker-identity/log/6/review", body: { verdict: "test" } }));
  });

  it("asks before saying somebody else was taken for you", async () => {
    const calls = member({}, [ROW]);
    await userEvent.click(await screen.findByRole("button", { name: "It wasn't me" }));
    expect(await screen.findByText("Was somebody else taken for you?")).toBeInTheDocument();
    expect(sent(calls)).toHaveLength(0);
    await waitFor(async () => {
      await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "It wasn't me" }));
      expect(sent(calls)[0]).toMatchObject({ body: { verdict: "not_me" } });
    });
  });

  it("a verdict can be changed", async () => {
    member({}, [{ ...ROW, review: "me" }]);
    await userEvent.click(await screen.findByRole("button", { name: "Change" }));
    expect(screen.getByRole("button", { name: "It wasn't me" })).toBeInTheDocument();
  });

  it("reads older entries from the last one shown", async () => {
    const page = Array.from({ length: 50 }, (_, n) => ({ ...ROW, id: 100 - n }));
    const calls = member({}, [], (_m, path) =>
      path.startsWith("me/speaker-identity/log?") ? jsonResponse(200, path.includes("before=51") ? [{ ...ROW, id: 3 }] : page) : undefined,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Show older" }));
    await waitFor(() => expect(screen.getAllByTestId("speaker-log-row")).toHaveLength(51));
    expect(calls.some((c) => c.path.endsWith("before=51"))).toBe(true);
    expect(screen.queryByRole("button", { name: "Show older" })).toBeNull();
  });
});

describe("the admin's part", () => {
  const admin = (house: Partial<SpeakerIdentityAdmin>, more?: Server) =>
    show(<AdminSpeakerIdentity />, (method, path, body) => {
      const own = more?.(method, path, body);
      if (own) return own;
      return path.startsWith("admin/speaker-identity") ? jsonResponse(200, { ...HOUSE, ...house }) : undefined;
    });

  it("is off by default and starts in trial", async () => {
    const calls = admin({ voice_source: "none" });
    await userEvent.click(await screen.findByRole("switch", { name: /voices Voxprint hears/ }));
    await waitFor(() => expect(sent(calls)[0]!.body).toEqual({ voice_source: "voxprint", trial_mode: true }));
    expect(screen.queryByRole("region", { name: "Whose phone and voice" })).toBeNull();
  });

  it("holds the trial until nothing blocks it, but going back is always possible", async () => {
    admin({ blockers: ["speech_files_kept"] });
    expect(await screen.findByText(BLOCKERS.speech_files_kept!)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: /^Trial/ })).toHaveAttribute("aria-disabled", "true");
  });

  it("warns when Home Assistant keeps speech files again after the trial", async () => {
    const calls = admin({ trial_mode: false, speech_files_kept: true });
    expect(await screen.findByText(/Speakers say nothing personal while/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("switch", { name: /^Trial/ }));
    await waitFor(() => expect(sent(calls)[0]!.body).toEqual({ voice_source: "voxprint", trial_mode: true }));
  });

  it("asks before it stops using the voices", async () => {
    const calls = admin({});
    await userEvent.click(await screen.findByRole("switch", { name: /voices Voxprint hears/ }));
    expect(sent(calls)).toEqual([]);
    await userEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(sent(calls)[0]!.body).toEqual({ voice_source: "none", trial_mode: true }));
  });

  it("switches personal answers without touching the tested mark", async () => {
    const calls = admin({});
    await userEvent.click(await screen.findByRole("checkbox", { name: "Personal answers at Kitchen" }));
    await waitFor(() => expect(sent(calls)[0]!.body).toEqual({ personal_answers: false }));
  });

  it("ticks a speaker as tested and keeps its other setting", async () => {
    const calls = admin({}, (method, path) =>
      method === "PUT" && path.includes("/speakers/") ? jsonResponse(409, { detail: { code: "no_voice_sensor" } }) : undefined,
    );
    await userEvent.click(await screen.findByRole("checkbox", { name: "Kitchen is tested" }));
    expect(await screen.findByText(new RegExp("no voice sensor for this speaker"))).toBeInTheDocument();
    expect(sent(calls)[0]).toMatchObject({
      path: "admin/speaker-identity/speakers/assist_satellite.kitchen",
      body: { personal_answers: true, tested: true },
    });
  });

  it("asks Home Assistant for names only when linking, and removes a link", async () => {
    const options = {
      persons: [{ entity_id: "person.ben", name: "Ben" }], phones: [{ entity_id: "sensor.b", name: "Ben's phone" }],
      voiceprints: [{ entity_id: "sensor.bv", name: "Ben's voice" }],
    };
    const calls = admin({}, (_m, path) => (path.endsWith("/options") ? jsonResponse(200, options) : undefined));
    await screen.findAllByTestId("identity-link");
    expect(calls.some((c) => c.path.endsWith("/options"))).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Link Ben" }));
    expect(await screen.findByRole("combobox", { name: /Their phone/ })).toHaveTextContent("Ben's phone");
    await userEvent.click(screen.getByRole("button", { name: "Remove link" }));
    await waitFor(() =>
      expect(sent(calls)[0]).toMatchObject({
        path: "admin/speaker-identity/members/ben",
        body: { ha_person_entity: null, presence_entity: null, voiceprint_entity: null },
      }),
    );
  });

  it("cannot save half a link", async () => {
    admin({}, (_m, path) => (path.endsWith("/options") ? jsonResponse(200, { persons: [], phones: [], voiceprints: [] }) : undefined));
    await userEvent.click(await screen.findByRole("button", { name: "Link Anna" }));
    expect(await screen.findByRole("button", { name: "Save link" })).toBeDisabled();
    expect(screen.getByText(/no phone or no voiceprint yet/)).toBeInTheDocument();
  });

  it("shows counts in words, never whose", async () => {
    admin({});
    const counts = await screen.findByRole("region", { name: "The last 30 days" });
    expect(within(counts).getAllByRole("listitem").map((l) => l.textContent)).toEqual([
      "Somebody was recognised: 4", "The voice add-on could not judge the voice: 2",
    ]);
  });
});

describe("the words", () => {
  it("an unknown code never reaches the screen", () => {
    expect(reasonWords("something_new")).toBe("Not recognised");
    expect(houseReasonWords("something_new")).toBe("Not recognised");
    for (const words of [...Object.values(REASONS), ...Object.values(BLOCKERS), ...Object.values(CODES)]) expect(words).not.toMatch(/_/);
  });
});
