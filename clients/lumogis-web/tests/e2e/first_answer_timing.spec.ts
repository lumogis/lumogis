// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — time to a first answer, on a real model (the label-gated web-e2e-ollama lane,
// `make web-e2e-ollama-prove`). A person signs in, skips the tour, taps the first starter
// question and sends it.
//
// The figure is RECORDED, not asserted: `time-to-first-answer-ms` goes into the test
// annotations and a log line. The only assertion is that an answer appears within 300 s, Core's
// chat timeout (a slower answer is already a failure the household would see). The first
// measured value is copied into the LUM-1009 Implementation Log and, at closure, a LUM-1008
// comment (its open question: 3B first-token time against the 300 s timeout).

import { test, expect } from "@playwright/test";

import { resetOnboardingCompletedAt, resetWowDismissedAt } from "./e2e-postgres";
import { hasSmokeCreds, smokeCredsSkipMessage, smokeEmail, smokePassword } from "./smoke-auth";

const expectOllama = process.env.LUMOGIS_E2E_EXPECT_OLLAMA === "1";
const SKIP_MESSAGE =
  "Set LUMOGIS_E2E_EXPECT_OLLAMA=1 (a real answer needs a model; the slim stack has no Ollama).";

// LUM-1041: follow-up suggestions are off here, so live timings stay comparable. Their cost on a
// real model is measured on purpose (LUM-1041 Pass 0; LUM-1027 decides for its own perf run).
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("lumogis-followups-hidden", "1"));
});

test.describe("LUM-1009 time to a first answer", () => {
  test.skip(!expectOllama, SKIP_MESSAGE);
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test.beforeEach(() => {
    resetOnboardingCompletedAt(smokeEmail);
    resetWowDismissedAt(smokeEmail);
  });

  test("the first starter question gets an answer", async ({ page }) => {
    test.setTimeout(360_000);
    await page.goto("/");
    await page.getByLabel("Email").fill(smokeEmail);
    const password = page.getByLabel("Password", { exact: true });
    await password.fill(smokePassword);
    const started = Date.now();
    await password.press("Enter");
    await expect(page).toHaveURL(/\/chat$/, { timeout: 60_000 });

    // Skip the tour, as a household in a hurry would.
    const skip = page.getByRole("dialog").getByRole("button", { name: /^skip$/i });
    await expect(skip).toBeVisible({ timeout: 30_000 });
    await skip.click({ force: true });
    await expect(page.getByRole("dialog")).toHaveCount(0, { timeout: 30_000 });

    const gate = page.getByTestId("wow-gate");
    await expect(gate).toBeVisible({ timeout: 30_000 });
    await gate.getByRole("button").first().click();
    await page.getByRole("button", { name: /^send/i }).click();

    const answer = page.getByLabel(/assistant message/i).first();
    await expect(answer).toHaveText(/\S/, { timeout: 300_000 });
    const ms = Date.now() - started;
    test.info().annotations.push({ type: "time-to-first-answer-ms", description: String(ms) });
    console.log(`time-to-first-answer-ms=${ms}`);
  });
});
