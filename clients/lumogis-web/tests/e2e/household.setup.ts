// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1011 — Playwright setup project `setup-household`: make sure the household has the second
// member the two-member specs expect (DEMO_MEMBER_*), through the real admin API.
//
// Single responsibility: seeding. It is the ONLY seeding point of the CI lane; a later spec that
// needs household state adds it here and keeps it idempotent (201 or 409), so a local run against
// an already-claimed stack keeps working.
//
// It never assumes the member is absent: a local re-run, or `verify-public-rc-full`, meets a 409
// and carries on. The default `testMatch` does not pick up `*.setup.ts`, so `chromium` never runs
// this file as a spec; the `setup-household` project in playwright.config.ts does.
//
// Not covered here, on purpose (the vacuous-test principle): who may create users, password
// policy and duplicate handling are server rules, proven in pytest
// (orchestrator/tests/test_admin_users*.py). This only drives the call.

import { test, expect } from "@playwright/test";

import { adminCreds, hasTwoUserCreds, memberCreds, twoUserCredsSkipMessage } from "./two-user-auth";

test("seed the second member (DEMO_MEMBER_*)", async ({ request, baseURL }) => {
  test.skip(!hasTwoUserCreds, twoUserCredsSkipMessage);
  const origin = baseURL ?? "";

  const login = await request.post("/api/v1/auth/login", {
    data: { email: adminCreds.email, password: adminCreds.password },
    headers: { Origin: origin },
  });
  expect(login.status(), `admin login failed: ${await login.text()}`).toBe(200);
  const { access_token: token } = (await login.json()) as { access_token: string };
  expect(token, "login returned no access_token").toBeTruthy();

  const create = await request.post("/api/v1/admin/users", {
    data: { email: memberCreds.email, password: memberCreds.password, role: "user" },
    headers: { Authorization: `Bearer ${token}` },
  });
  // 201 created now, 409 already there (a re-run). Anything else fails with the body.
  const status = create.status();
  const body = status === 201 || status === 409 ? "" : await create.text();
  expect([201, 409], `POST /api/v1/admin/users returned ${status}: ${body}`).toContain(status);
});
