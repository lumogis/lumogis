// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-886 — two source-scanning guards that make the "per-member browser state registers
// with the sign-out boundary" contract mechanical (the plan's tests 56 and 57):
//
//  * no wholesale clear: `sessionStorage.clear()`, `localStorage.clear()` and idb-keyval
//    `clear()` would destroy the login flash, device preferences and the capture outbox
//    (the only copy of an unsynced capture);
//  * storage inventory: every `src` file that touches browser storage is classified below,
//    so a NEW file doing so fails CI until someone decides whether its keys are per-member
//    (add a step to `auth/clientStateBoundary.ts`), the only copy (owner-fence it) or
//    device/flow state (keep it).

import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { SRC_DIR, stripComments, walkSourceFiles } from "../helpers/sourceFiles";

const files = walkSourceFiles(SRC_DIR).map((f) => ({
  rel: path.relative(SRC_DIR, f).split(path.sep).join("/"),
  code: stripComments(readFileSync(f, "utf8")),
}));

/** Every src file that touches browser storage, with its class from the plan's storage contract. */
const INVENTORY: Record<string, string> = {
  "api/pendingSignOut.ts":
    "device/flow: sign-out Core has not received yet (LUM-933), no member data; removed when sent or at the next sign-in",
  "api/invites.ts": "flow: invite onboarding hint — removed by the full sign-out wipe (clearInviteOnboardingHint)",
  "auth/AuthProvider.tsx": "flow: login flash read — kept (never cleared wholesale)",
  "auth/clientStateBoundary.ts": "boundary: the only place that wipes per-member state",
  "components/GraphOfferLine.tsx": "device/flow: dismissed knowledge-graph offer line (a household setting, not per member) — kept",
  "components/shell/ModelNotice.tsx":
    "device/flow: dismissed no-model notice (about the household computer, same for every member) — kept",
  "design/chatSavedNote.ts": "device/flow: 'chats are saved' note seen flag (LUM-1047), on this device only — kept",
  "design/devTools.ts": "device/flow: show-developer-tools display choice (LUM-993) — kept",
  "design/followUpsShown.ts": "device/flow: suggest-follow-up-questions display choice (LUM-1041), on this device only — kept",
  "design/sidebarCollapse.ts": "device/flow: kept",
  "design/theme.ts": "device/flow: kept",
  "design/thinkingShown.ts": "device/flow: show-the-model's-thinking display choice (LUM-1013), on this device only — kept",
  "features/admin/AdminSystemStatusView.tsx": "device/flow: admin update-dismiss — kept",
  "features/documents/FamilyFolderHint.tsx": "device/flow: family folder hint dismissed with Not now (LUM-893), a household setting, not per member — kept",
  "features/auth/ResetPasswordPage.tsx": "device/flow: login flash writer — kept",
  "features/chat/threadStore.ts": "per-member: wiped by clientStateBoundary (clearPersistedThreads)",
  "features/email/activation.ts": "per-member hint: wiped by clientStateBoundary (clearCachedEmailActivated)",
  "features/me/onlineWeekSeen.ts": "per-member hint: wiped by clientStateBoundary (clearOnlineWeekSeen)",
  "features/invite/InviteRedemptionPage.tsx": "flow: invite onboarding hint writer — removed by the full sign-out wipe",
  "features/me/MeProfileView.tsx": "device/flow: login flash writer — kept",
  // VERIFY-PLAN: updated to match implementation (LUM-917 D9 writes the flash before logout()).
  "features/me/DeleteAccountSection.tsx": "device/flow: login flash writer (Delete my account, LUM-188) — kept",
  "features/me/SignOutEverywhereSection.tsx": "device/flow: login flash writer (Sign out everywhere, LUM-917) — kept",
  "features/onboarding/OnboardingGate.tsx": "flow: invite onboarding hint reader",
  "features/onboarding/useOnboardingStatus.ts": "flow: invite onboarding hint remover",
  "pwa/captureOutbox.ts":
    "only copy: `lumogis:capture-notes:` rows with unsent content are owner-fenced by owner_user_id and kept at sign-out; clean rows (the server has everything) are removed by clientStateBoundary (purgeCleanRows); `moved` records (ids only) are kept",
  "pwa/drafts.ts": "per-member: wiped by clientStateBoundary (clearAllDrafts, by prefix)",
  "pwa/install/dismissal.ts": "device/flow: iPhone install-sheet snooze (LUM-988) — kept",
  "pwa/install/phoneAddress.ts": "device/flow: typed phone address of the household computer (LUM-988) — kept",
  "pwa/queryPersistence.ts": "per-member (empty allowlist today): wiped by clientStateBoundary (clearPersistedQueryCache)",
  "pwa/shareInbox.ts":
    "only copy: shares waiting to become notes (LUM-978), owner-fenced by owner_user_id and kept at sign-out; the signed-in-member marker is wiped by clientStateBoundary (clearShareOwner)",
  "pwa/secureAddressDismissal.ts": "device/flow: dismissed secure-address notice (the household address, same for every member) — kept",
};

describe("no wholesale storage clear (LUM-886 test 56)", () => {
  it("no src file calls sessionStorage.clear() or localStorage.clear(), optional chaining included", () => {
    const offenders = files.filter((f) => /(?:session|local)Storage\s*\??\.\s*clear\s*\(/.test(f.code)).map((f) => f.rel);
    expect(offenders).toEqual([]);
  });

  it("no file that imports idb-keyval calls or imports its clear()", () => {
    const offenders = files
      .filter((f) => /from\s+["']idb-keyval["']/.test(f.code))
      .filter((f) => /\bclear\s*\(/.test(f.code) || /import\s*\{[^}]*\bclear\b[^}]*\}\s*from\s+["']idb-keyval["']/.test(f.code))
      .map((f) => f.rel);
    expect(offenders).toEqual([]);
  });
});

describe("storage inventory (LUM-886 test 57)", () => {
  it("every src file that touches browser storage is classified", () => {
    const touching = files
      .filter((f) => /\b(?:localStorage|sessionStorage)\b|from\s+["']idb-keyval["']/.test(f.code))
      .map((f) => f.rel)
      .sort();
    expect(touching).toEqual(Object.keys(INVENTORY).sort());
  });
});
