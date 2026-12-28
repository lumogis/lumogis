// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * LUM-881 — the copy table. Cases are keyed on named `/me/privacy-mode`
 * payloads and carry the expected table ROW NUMBER, so a wrong selection rule
 * fails on the row even if the strings were copied from the implementation.
 */
import { describe, expect, it } from "vitest";

import type { ModelDescriptor } from "../../../src/api/models";
import type { MePrivacyModeResponse } from "../../../src/api/privacyMode";
import {
  catalogHasPrivacyBlock,
  privacyBlockCopy,
  type PrivacyHintCopy,
  type PrivacyHintSurface,
} from "../../../src/features/_shared/privacyBlockCopy";

type Level = "local_only" | "allow_lookups" | "allow_cleaned" | "allow_cloud";

function me(instance: Level, opts: { restriction?: "inherit" | "allow_cleaned" | "allow_lookups" | "local_only" } = {}): MePrivacyModeResponse {
  const restriction = opts.restriction ?? "inherit";
  const rank: Record<Level, number> = { local_only: 0, allow_lookups: 1, allow_cleaned: 2, allow_cloud: 3 };
  const cap: Level = restriction === "inherit" ? "allow_cloud" : restriction;
  return {
    instance: { privacy_mode: instance, privacy_effective: instance },
    user_restriction: restriction,
    privacy_effective: rank[cap] < rank[instance] ? cap : instance,
    choices: (["local_only", "allow_lookups", "allow_cleaned", "allow_cloud"] as const).filter((l) => rank[l] <= rank[instance]),
  };
}

const PAYLOADS: Record<string, MePrivacyModeResponse | null> = {
  allowCloud: me("allow_cloud"),
  fetchFailed: null,
  localOnly: me("local_only"),
  lookups: me("allow_lookups"),
  cleaned: me("allow_cleaned"),
  ownCleaned: me("allow_cloud", { restriction: "allow_cleaned" }),
  ownLookups: me("allow_cloud", { restriction: "allow_lookups" }),
  ownLocalOnly: me("allow_cloud", { restriction: "local_only" }),
};

// The household link says that the admin wants online AI (LUM-1125); the member's own does not.
const ADMIN = "/settings/privacy?online-ai=on";
const OWN = "/settings/privacy";
const ASK = "Ask your household admin if you need them.";
const link = (to: string | null, label: string | null) => ({ linkTo: to, linkLabel: label });
const copy = (text: string, to: string | null = null, label: string | null = null): PrivacyHintCopy => ({
  text,
  ...link(to, label),
});

interface Case {
  payload: keyof typeof PAYLOADS;
  isAdmin: boolean;
  surface: PrivacyHintSurface;
  adminTier?: boolean;
  row: number | null;
  expected: PrivacyHintCopy | null;
}

const OWN_PICKER = "Online models are off because you chose a stricter privacy level for yourself.";
const OWN_KEY = "Online models stay off for you because you chose a stricter privacy level for yourself.";

const CASES: Case[] = [
  // Row 1
  { payload: "allowCloud", isAdmin: true, surface: "picker", row: 1, expected: null },
  { payload: "allowCloud", isAdmin: false, surface: "key-save", row: 1, expected: null },
  // Row 2
  {
    payload: "fetchFailed", isAdmin: true, surface: "picker", row: 2,
    expected: copy("Online models are off because of the privacy level.", ADMIN, "Privacy level settings"),
  },
  {
    payload: "fetchFailed", isAdmin: false, surface: "picker", row: 2,
    expected: copy(`Online models are off because of the privacy level. ${ASK}`),
  },
  { payload: "fetchFailed", isAdmin: true, surface: "key-save", row: 2, expected: null },
  { payload: "fetchFailed", isAdmin: false, surface: "key-save", row: 2, expected: null },
  // Row 3 — the household level is named in words, at both lower levels
  {
    payload: "localOnly", isAdmin: true, surface: "picker", row: 3,
    expected: copy("Online models are off because the household privacy level is Local only.", ADMIN, "Change the privacy level"),
  },
  {
    payload: "cleaned", isAdmin: false, surface: "picker", row: 3,
    expected: copy(`Online models are off because your household's privacy level is Online AI, cleaned. ${ASK}`),
  },
  {
    payload: "ownCleaned", isAdmin: false, surface: "picker", row: 4,
    expected: copy(OWN_PICKER, OWN, "Change your privacy level"),
  },
  {
    payload: "localOnly", isAdmin: false, surface: "picker", row: 3,
    expected: copy(`Online models are off because your household's privacy level is Local only. ${ASK}`),
  },
  {
    payload: "localOnly", isAdmin: true, surface: "key-save", row: 3,
    expected: copy("Online models stay off while the household privacy level is Local only.", ADMIN, "Change the privacy level"),
  },
  {
    payload: "localOnly", isAdmin: false, surface: "key-save", row: 3,
    expected: copy(`Online models stay off while your household's privacy level is Local only. ${ASK}`),
  },
  {
    payload: "localOnly", isAdmin: true, surface: "key-save", adminTier: true, row: 3,
    expected: copy("Online models stay off while the household privacy level is Local only.", ADMIN, "Change the privacy level"),
  },
  {
    payload: "lookups", isAdmin: true, surface: "picker", row: 3,
    expected: copy(
      "Online models are off because the household privacy level is Local AI + online lookups.",
      ADMIN,
      "Change the privacy level",
    ),
  },
  {
    payload: "lookups", isAdmin: false, surface: "key-save", row: 3,
    expected: copy(
      `Online models stay off while your household's privacy level is Local AI + online lookups. ${ASK}`,
    ),
  },
  // Row 4 — the household allows online AI; this member chose a stricter level
  { payload: "ownLookups", isAdmin: false, surface: "picker", row: 4, expected: copy(OWN_PICKER, OWN, "Change your privacy level") },
  { payload: "ownLocalOnly", isAdmin: true, surface: "key-save", row: 4, expected: copy(OWN_KEY, OWN, "Change your privacy level") },
  { payload: "ownLocalOnly", isAdmin: true, surface: "key-save", adminTier: true, row: 4, expected: null },
  { payload: "ownLocalOnly", isAdmin: true, surface: "picker", adminTier: true, row: 4, expected: copy(OWN_PICKER, OWN, "Change your privacy level") },
];

describe("privacyBlockCopy", () => {
  it.each(CASES.map((c, i) => [`#${i} row ${c.row} ${c.payload} admin=${c.isAdmin} ${c.surface}${c.adminTier ? " adminTier" : ""}`, c] as const))(
    "%s",
    (_name, c) => {
      const out = privacyBlockCopy({
        me: PAYLOADS[c.payload],
        isAdmin: c.isAdmin,
        surface: c.surface,
        adminTier: c.adminTier,
      });
      expect(out).toEqual(c.expected);
    },
  );

  it("sends everyone to Settings → Privacy, never a household-view address", () => {
    for (const payload of Object.values(PAYLOADS)) {
      for (const surface of ["picker", "key-save"] as const) {
        for (const isAdmin of [false, true]) {
          const out = privacyBlockCopy({ me: payload, isAdmin, surface });
          if (out?.linkTo) {
            expect(out.linkTo.split("?")[0]).toBe("/settings/privacy");
            expect(out.linkTo).not.toContain("view=household");
          }
        }
      }
    }
  });

  it("says nothing about a lock", () => {
    for (const payload of Object.values(PAYLOADS)) {
      for (const surface of ["picker", "key-save"] as const) {
        expect(privacyBlockCopy({ me: payload, isAdmin: true, surface })?.text ?? "").not.toMatch(/lock/i);
      }
    }
  });
});

describe("catalogHasPrivacyBlock", () => {
  const m = (over: Partial<Omit<ModelDescriptor, "disabled_reason">> & { disabled_reason?: unknown }): ModelDescriptor =>
    ({ id: "x", label: "X", is_local: false, enabled: false, provider: "p", ...over }) as ModelDescriptor;

  it("is false for an empty catalog", () => {
    expect(catalogHasPrivacyBlock([])).toBe(false);
  });
  it("is false when no model reads privacy_mode (other reasons, omitted, unknown)", () => {
    expect(
      catalogHasPrivacyBlock([
        m({ disabled_reason: "no_credentials" }),
        m({ disabled_reason: "optional_disabled" }),
        m({}),
        m({ disabled_reason: null }),
        m({ disabled_reason: "something_new" }),
      ]),
    ).toBe(false);
  });
  it("is true when one model reads privacy_mode", () => {
    expect(catalogHasPrivacyBlock([m({ enabled: true }), m({ disabled_reason: "privacy_mode" })])).toBe(true);
  });
});
