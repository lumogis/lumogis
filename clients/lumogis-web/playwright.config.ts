// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Playwright config — parent plan Phase 1 Pass 1.5 step 17.
// Default baseURL is http://127.0.0.1 (Caddy on port 80). Override with
// PLAYWRIGHT_BASE_URL when testing another host.
//
// LUM-1011 — LUMOGIS_E2E_FRESH_STACK=1 means "this stack is UNCLAIMED: claim it through the real
// /setup page and seed the second household member before any other spec runs". The two setup
// projects below do that, and `chromium` / `chromium-smoke-shared-user` depend on them. Without
// the flag the setup projects are still in the run, but `setup_first_admin` skips (no
// LUMOGIS_E2E_SETUP_BASE_URL) and `household.setup.ts` is idempotent, so `verify-public-rc-full`
// and local runs against an already-claimed stack behave as before.

import { existsSync } from "node:fs";

import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1";
const proveMode = process.env.E2E_REQUIRE_CREDS === "1";
const freshStack = process.env.LUMOGIS_E2E_FRESH_STACK === "1";

// LUM-1025 / ADR 284 — which specs run. `full` (the default) runs everything. `journey` runs only
// the core journeys below: CI runs it on every push to dev, and the full suite on PRs into main,
// nightly and by hand (`.github/workflows/web-e2e.yml`). The setup projects always run. Keep this
// set near 10 minutes of Playwright time on one worker; a new spec goes here only if it proves a
// journey a household cannot do without. A caller may add spec files to the journey set with
// LUMOGIS_E2E_EXTRA_SPECS (comma-separated names without `.spec.ts`; journey suite only).
const suite = process.env.LUMOGIS_E2E_SUITE ?? "full";
if (suite !== "full" && suite !== "journey") {
  throw new Error(`LUMOGIS_E2E_SUITE must be "full" or "journey", not "${suite}"`);
}
const JOURNEY_SPECS = [
  // First run and onboarding (the claim itself is the `setup-claim` project).
  "first_run_walk",
  "onboarding_dismiss_persists",
  // Sign in and out.
  "phone_preauth",
  "forgot_password",
  "signout-client-state-live",
  // Notes: write, edit, reopen, photo, voice, offline, delete (LUM-977).
  "capture-notes-live",
  // Chat: send, stop, model pick, list and reopen.
  "chat-basics",
  "chat_journey",
  "chat-web-search",
  "chat-conversation-history",
  // Documents: upload and ask.
  "documents",
  "library_attachment",
  // Search.
  "search",
  // Invite, the second member's first sign-in, and member isolation.
  "household_invite",
  "household_invite_redeem",
  "member_isolation",
  // Settings and the admin area.
  "settings_nav",
  "privacy_mode_hint",
  "admin_shell",
  "admin_system_status",
  "admin_users",
  "shell_nav",
];
for (const name of JOURNEY_SPECS) {
  // A renamed spec would otherwise drop out of the push set without a word.
  if (!existsSync(new URL(`./tests/e2e/${name}.spec.ts`, import.meta.url))) {
    throw new Error(`JOURNEY_SPECS names ${name}.spec.ts, which does not exist`);
  }
}
const EXTRA_SPECS = (process.env.LUMOGIS_E2E_EXTRA_SPECS ?? "")
  .split(",")
  .map((name) => name.trim())
  .filter(Boolean)
  // The claim spec always runs as the `setup-claim` project, never as a regular spec.
  .filter((name) => name !== "setup_first_admin");
if (EXTRA_SPECS.length && suite !== "journey") {
  throw new Error("LUMOGIS_E2E_EXTRA_SPECS needs LUMOGIS_E2E_SUITE=journey");
}
for (const name of EXTRA_SPECS) {
  if (!/^[A-Za-z0-9_-]+$/.test(name)) {
    throw new Error(`LUMOGIS_E2E_EXTRA_SPECS has a bad spec name: ${JSON.stringify(name)}`);
  }
  if (!existsSync(new URL(`./tests/e2e/${name}.spec.ts`, import.meta.url))) {
    throw new Error(`LUMOGIS_E2E_EXTRA_SPECS names ${name}.spec.ts, which does not exist`);
  }
}
// A filter, not `[...new Set()]`: tsconfig.node.json sets no target, so Set spread fails `tsc -b`.
const journeyGlobs = [...JOURNEY_SPECS, ...EXTRA_SPECS]
  .filter((name, i, all) => all.indexOf(name) === i)
  .map((name) => `**/${name}.spec.ts`);

// LUM-1153 — LUMOGIS_E2E_SHARD="1/3" runs that third of the suite (CI splits the full suite on
// GitHub's machines). The setup projects run in every shard. Unset means no split.
const shardValue = process.env.LUMOGIS_E2E_SHARD;
const shardMatch = /^([1-9]\d*)\/([1-9]\d*)$/.exec(shardValue ?? "");
const shard = shardMatch ? { current: Number(shardMatch[1]), total: Number(shardMatch[2]) } : null;
if (shardValue !== undefined && (!shard || shard.current > shard.total)) {
  throw new Error(`LUMOGIS_E2E_SHARD must look like "1/3", not ${JSON.stringify(shardValue)}`);
}

// Specs that sign in as the one smoke user in ways that revoke each other, so they run in one
// worker on their own project (see the comment on `projects`). Reasons per entry are below.
const SHARED_USER_SPECS = [
  "**/me_admin_mobile_shell.spec.ts",
  "**/admin_users_mobile.spec.ts",
  "**/phase_2b_mobile_surfaces.spec.ts",
  "**/phase_2c_mobile_dense.spec.ts",
  "**/phase_2d_mobile_documents.spec.ts",
  "**/onboarding_dismiss_persists.spec.ts",
  "**/admin_ollama_mutations.spec.ts",
  "**/chat-degradation.spec.ts",
  "**/chat-sidebar-mobile.spec.ts",
  "**/privacy_mode_hint.spec.ts",
  "**/admin_knowledge_graph.spec.ts",
  "**/admin_knowledge_graph_toggle.spec.ts",
  "**/admin_web_search.spec.ts",
  "**/admin_home_assistant.spec.ts",
  "**/admin_app_update.spec.ts",
  "**/admin_kg_tools.spec.ts",
  "**/admin_secure_address.spec.ts",
  "**/admin_integrity.spec.ts",
  "**/chat_library_empty.spec.ts",
  "**/voice_dictation_status.spec.ts",
  // LUM-994: real-model chat; several tabs of one smoke user.
  "**/chat-saved-live.spec.ts",
  // LUM-1009: reset the smoke user's onboarding and wow state, so one worker.
  "**/first_run_walk.spec.ts",
  "**/first_answer_timing.spec.ts",
  // LUM-988: resets the smoke user's onboarding, so one worker.
  "**/phone_install.spec.ts",
  // LUM-1018: owns the smoke user's instructions row, so one worker.
  "**/personal_instructions.spec.ts",
  // LUM-1222: owns the smoke user's facts, so one worker.
  "**/facts.spec.ts",
  // LUM-1016: signs in as the smoke admin once per test, so one worker.
  "**/phone_layout.spec.ts",
  // LUM-977: both sign in as the smoke user and change its notes, so one worker.
  "**/capture_notes.spec.ts",
  "**/capture-notes-live.spec.ts",
  // LUM-1040: signs in as the smoke user and creates and deletes a project, so one worker.
  "**/projects.spec.ts",
  // LUM-1085: signs in as the smoke admin once per test, so one worker.
  "**/standard_model.spec.ts",
];

export default defineConfig({
  testDir: "./tests/e2e",
  shard,
  fullyParallel: !proveMode,
  workers: proveMode ? 1 : undefined,
  timeout: proveMode ? 120_000 : 30_000,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  // CI also writes Playwright's JSON report: scripts/playwright-skip-summary.mjs reads it to list
  // every skipped test and to fail the job on a skip that is not on its allowlist (LUM-1011).
  reporter: process.env.CI
    ? [["list"], ["json", { outputFile: "playwright-report/results.json" }]]
    : [["list"]],
  use: {
    ...devices["Desktop Chrome"],
    baseURL,
    trace: "on-first-retry",
    ...(proveMode ? { contextOptions: { reducedMotion: "reduce" as const } } : {}),
  },
  // Family-LAN auth uses a single active refresh-token jti per user; parallel
  // browser logins as the same smoke user revoke each other. Run those specs
  // in one worker (fullyParallel: false on this project only).
  projects: [
    // LUM-1011 — claim the unclaimed stack once. A claim cannot be retried on the same stack, so
    // no retries here: a flaky claim fails loudly instead of meeting a 409 on retry.
    {
      name: "setup-claim",
      testMatch: "**/setup_first_admin.spec.ts",
      retries: 0,
      fullyParallel: false,
      workers: 1,
    },
    // Seeds the second member (DEMO_MEMBER_*) through the admin API. Idempotent.
    {
      name: "setup-household",
      testMatch: "**/household.setup.ts",
      retries: 0,
      dependencies: ["setup-claim"],
    },
    {
      name: "chromium",
      dependencies: freshStack ? ["setup-household"] : [],
      ...(suite === "journey" ? { testMatch: journeyGlobs } : {}),
      testIgnore: [
        // Runs as the `setup-claim` project (once, in a fixed order), never as a regular spec.
        "**/setup_first_admin.spec.ts",
        "**/demo/**",
        // Its own lane: playwright.screenshots.config.ts (`make web-screenshots`).
        // testDir is ./tests/e2e, which otherwise swallows this subdirectory and
        // makes the default e2e run take screenshots nobody asked for, and, with
        // README_PICTURES set, rewrite the tracked pictures in branding/screenshots.
        "**/screenshots/**",
        ...SHARED_USER_SPECS,
      ],
    },
    {
      name: "chromium-smoke-shared-user",
      dependencies: freshStack ? ["setup-household"] : [],
      testMatch:
        suite === "journey"
          ? SHARED_USER_SPECS.filter((glob) => journeyGlobs.includes(glob))
          : SHARED_USER_SPECS,
      fullyParallel: false,
      workers: 1,
    },
  ],
});
