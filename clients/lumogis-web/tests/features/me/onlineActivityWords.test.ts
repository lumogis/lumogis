// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1038 — the sentences of "What went online" are the contract: one row per branch.
import { describe, expect, it } from "vitest";

import type { ModelDescriptor } from "../../../src/api/models";
import type { HouseholdOnlineActivityResponse, OnlineActivityResponse } from "../../../src/api/onlineActivity";
import {
  KIND_WORDS,
  adminSeesLine,
  backgroundLines,
  checksFailedLine,
  cleanedLine,
  connectedAppLine,
  headline,
  householdHeaderLine,
  localLine,
  lookupLine,
  memberName,
  otherLine,
  recordedSinceLine,
  sentWithLine,
  zoneLine,
  zoneNote,
} from "../../../src/features/me/onlineActivityWords";

const CATALOG = [
  { id: "claude", label: "Claude" },
  { id: "chatgpt", label: "GPT-4o" },
] as unknown as ModelDescriptor[];

function resp(over: Partial<OnlineActivityResponse> = {}): OnlineActivityResponse {
  return {
    week: 1,
    week_start: "2026-12-06T23:00:00Z",
    week_end: "2026-12-13T23:00:00Z",
    timezone: "Europe/Berlin",
    timezone_source: "saved",
    online_questions: 0,
    local_questions: 0,
    by_model: [],
    kinds: [],
    chats: [],
    more_chats: 0,
    other_online: 0,
    recorded_since: null,
    lookup_models: [],
    connected_app_last_used_at: null,
    background_online: [],
    checks_failed: [],
    ...over,
  };
}

describe("headline", () => {
  it("says nothing was asked, for last week and this week", () => {
    expect(headline(resp(), CATALOG)).toBe("Last week you didn't ask Lumogis anything in chat.");
    expect(headline(resp({ week: 0 }), CATALOG)).toBe("No questions yet this week.");
  });

  it("never claims more than chat questions when none went online", () => {
    expect(headline(resp({ local_questions: 4 }), CATALOG)).toBe(
      "Last week none of your chat questions went to an online AI model.",
    );
    expect(headline(resp({ week: 0, local_questions: 1 }), CATALOG)).toBe(
      "This week so far none of your chat questions went to an online AI model.",
    );
  });

  it("names one model, many models, an unlisted id and an unnamed model", () => {
    expect(headline(resp({ online_questions: 3, by_model: [{ model: "claude", questions: 3 }] }), CATALOG)).toBe(
      "Last week 3 of your questions went to Claude (online).",
    );
    expect(
      headline(
        resp({
          online_questions: 4,
          by_model: [
            { model: "claude", questions: 3 },
            { model: "chatgpt", questions: 1 },
          ],
        }),
        CATALOG,
      ),
    ).toBe("Last week 4 of your questions went online: 3 to Claude, 1 to GPT-4o.");
    expect(headline(resp({ online_questions: 1, by_model: [{ model: "old-model", questions: 1 }] }), CATALOG)).toContain(
      "went to old-model (online)",
    );
    expect(headline(resp({ online_questions: 1, by_model: [{ model: "", questions: 1 }] }), CATALOG)).toContain(
      "an unnamed model",
    );
  });

  it("never says the documents stayed at home", () => {
    const all = [
      headline(resp({ online_questions: 2, by_model: [{ model: "claude", questions: 2 }] }), CATALOG),
      headline(resp({ local_questions: 2 }), CATALOG),
      lookupLine(resp({ lookup_models: ["claude"] }), CATALOG) ?? "",
    ].join(" ");
    expect(all).not.toMatch(/stayed at home|left your home|nothing left/i);
  });
});

describe("the lines under the headline", () => {
  it.each([
    [undefined, 3, null],
    [0, 3, null],
    [2, 5, "Of the online questions, 2 went as text you had checked, with names and numbers hidden."],
    [5, 5, "All online questions went as text you had checked, with names and numbers hidden."],
    [1, 1, "The online question went as text you had checked, with names and numbers hidden."],
  ])("cleanedLine: %s of %s online questions (LUM-1128)", (cleaned, online, line) => {
    expect(cleanedLine(resp({ online_questions: online, cleaned_questions: cleaned }))).toBe(line);
  });

  it("localLine needs both online and local questions", () => {
    expect(localLine(resp({ online_questions: 1, local_questions: 1 }))).toBe(
      "The other one was answered on this computer.",
    );
    expect(localLine(resp({ online_questions: 1, local_questions: 38 }))).toBe(
      "The other 38 were answered on this computer.",
    );
    expect(localLine(resp({ online_questions: 0, local_questions: 3 }))).toBeNull();
    expect(localLine(resp({ online_questions: 2, local_questions: 0 }))).toBeNull();
  });

  it("sentWithLine words every kind and falls back for an unknown one", () => {
    expect(sentWithLine(resp())).toBeNull();
    expect(
      sentWithLine(
        resp({
          kinds: [
            { kind: "library", questions: 2 },
            { kind: "email", questions: 1 },
            { kind: "something_new", questions: 1 },
          ],
        }),
      ),
    ).toBe("Sent with them: parts of your documents (2), an email (1), other pieces (1).");
    // Every DataClass value the router writes, bar `typed`, has words.
    for (const k of [
      "history",
      "history_kept_local",
      "library",
      "attachment_text",
      "photo",
      "email",
      "money",
      "id_document",
      "instructions",
      "memory",
      "tool_result",
      "web",
      "unlabelled",
    ]) {
      expect(KIND_WORDS[k], k).toBeTruthy();
    }
    expect(KIND_WORDS.typed).toBeUndefined();
  });

  it("lookupLine says what a model can reach, and that it is not counted", () => {
    expect(lookupLine(resp(), CATALOG)).toBeNull();
    const one = lookupLine(resp({ lookup_models: ["claude"] }), CATALOG)!;
    expect(one).toBe(
      "Claude can also look things up in your Lumogis while answering, such as your documents. What they look up is not counted here.",
    );
    expect(lookupLine(resp({ lookup_models: ["claude", "chatgpt"] }), CATALOG)).toMatch(/^Claude and GPT-4o can also/);
  });

  it("otherLine names the retried questions, one and many", () => {
    expect(otherLine(resp())).toBeNull();
    expect(otherLine(resp({ other_online: 1 }))).toMatch(/^One more is not in a chat listed here: .*asked again after an error\.$/);
    expect(otherLine(resp({ other_online: 3 }))).toMatch(/^3 more are not in a chat listed here: /);
  });

  it("recordedSinceLine shows only when the record began after the week did", () => {
    expect(recordedSinceLine(resp())).toBeNull();
    expect(recordedSinceLine(resp({ recorded_since: "2026-12-01T00:00:00Z" }))).toBeNull();
    expect(recordedSinceLine(resp({ recorded_since: "2026-12-09T12:00:00Z" }))).toBe(
      "Lumogis has kept this record since Wed 9 Dec. Questions before then are not counted.",
    );
  });

  it("connectedAppLine says used, and that what the app sends is its own", () => {
    expect(connectedAppLine(resp())).toBeNull();
    expect(connectedAppLine(resp({ connected_app_last_used_at: "2026-12-10T10:00:00Z" }))).toBe(
      "A connected AI app last used your Lumogis on Thu 10 Dec. What it sends online is up to that app.",
    );
  });

  it("backgroundLines has one sentence per online task", () => {
    expect(backgroundLines(resp(), CATALOG)).toEqual([]);
    expect(
      backgroundLines(
        resp({
          background_online: [
            { task: "signal_enrichment", model: "claude" },
            { task: "relation_extraction", model: "chatgpt" },
          ],
        }),
        CATALOG,
      ),
    ).toEqual([
      "Lumogis may also use Claude online to summarise the feeds and pages it follows.",
      "Lumogis may also use GPT-4o online to find links in memories that connected AI apps add.",
    ]);
  });

  it("checksFailedLine names each failed check", () => {
    expect(checksFailedLine(resp())).toBeNull();
    expect(checksFailedLine(resp({ checks_failed: ["lookups"] }))).toBe(
      "Lumogis couldn't check which models can look things up this time.",
    );
    expect(checksFailedLine(resp({ checks_failed: ["lookups", "connected_apps", "background"] }))).toBe(
      "Lumogis couldn't check which models can look things up, connected AI apps, background tasks this time.",
    );
  });
});

describe("zone and admin lines", () => {
  it("zoneLine names the zone; the UTC note shows until a zone is saved", () => {
    expect(zoneLine(resp())).toBe(
      "Weeks run Monday to Sunday (Europe/Berlin). Lumogis shows this week and last week only.",
    );
    expect(zoneNote(resp({ timezone_source: "saved" }))).toBeNull();
    expect(zoneNote(resp({ timezone_source: "browser" }))).toBe(
      "The Monday notification goes by the server's clock until you set your time zone.",
    );
    expect(zoneNote(resp({ timezone_source: "utc" }))).not.toBeNull();
  });

  it("adminSeesLine says counts and models, not the questions, and the data download", () => {
    expect(adminSeesLine()).toBe(
      "Your household admin can see how many of your questions went online, to which models, and how many had names and numbers hidden, but not the questions themselves. An admin can also download your data.",
    );
  });

  it("the household header speaks about the page and flags a UTC fallback", () => {
    const h = (source: HouseholdOnlineActivityResponse["timezone_source"], tz: string) =>
      householdHeaderLine({ timezone: tz, timezone_source: source });
    expect(h("saved", "Europe/Berlin")).toBe(
      "This page shows how many questions went online, not which ones: no questions, chat names or times. Weeks run in your time zone (Europe/Berlin).",
    );
    expect(h("utc", "UTC")).toContain("Weeks run in your time zone (UTC: no time zone was found).");
    expect(h("saved", "Europe/Berlin")).not.toMatch(/cannot see|can't see/i);
  });

  it("memberName falls back for a member with no label", () => {
    expect(memberName("Amy")).toBe("Amy");
    expect(memberName(null)).toBe("A member");
  });
});
