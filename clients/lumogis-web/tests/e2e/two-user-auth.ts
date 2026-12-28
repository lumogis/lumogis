// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Parameterised login for two-user household Playwright proofs (LUM-582/583/585).

import { expect, type Page } from "@playwright/test";

import { dismissOnboardingIfPresent } from "./smoke-auth";

export const adminCreds = {
  email: process.env.LUMOGIS_WEB_SMOKE_EMAIL ?? "",
  password: process.env.LUMOGIS_WEB_SMOKE_PASSWORD ?? "",
};

export const memberCreds = {
  email: process.env.DEMO_MEMBER_EMAIL ?? "",
  password: process.env.DEMO_MEMBER_PASSWORD ?? "",
};

export const hasTwoUserCreds =
  adminCreds.email.length > 0 &&
  adminCreds.password.length >= 12 &&
  memberCreds.email.length > 0 &&
  memberCreds.password.length >= 12;

export const twoUserCredsSkipMessage =
  "Set LUMOGIS_WEB_SMOKE_* (admin) and DEMO_MEMBER_* (member, ≥12 chars) for two-user live proofs.";

export async function loginAs(page: Page, email: string, password: string): Promise<void> {
  await page.goto("/");
  await expect(page.getByLabel("Email")).toBeVisible();
  await page.getByLabel("Email").fill(email);
  const pw = page.getByLabel("Password", { exact: true });
  await pw.fill(password);
  await pw.press("Enter");
  await page.waitForURL(/\/chat$/, { timeout: 60_000 });
  await dismissOnboardingIfPresent(page);
}

/** Sign out by hand, on a wide screen or a phone; device notes that were never sent are kept. */
export async function signOut(page: Page): Promise<void> {
  // Wide screen: the account menu in the sidebar. Phone (390 px): the "More" tab opens a sheet
  // that holds "Sign out" (see shell_nav.spec.ts); a plain member has no More tab, because
  // Settings is the fifth tab, and signs out at the end of /settings instead (SettingsHome).
  // LUM-1011: the only divergence between the two runs.
  const account = page.getByRole("button", { name: "Account menu" });
  const more = page.getByRole("navigation", { name: "Primary navigation" }).getByRole("button", { name: /^More/ });
  if (await account.isVisible().catch(() => false)) {
    await account.click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
  } else if (await more.isVisible().catch(() => false)) {
    await more.click();
    await page.getByRole("dialog", { name: "More" }).getByRole("button", { name: "Sign out" }).click();
  } else {
    await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Settings" }).click();
    await page.getByRole("button", { name: "Sign out" }).click();
  }
  // LUM-933: with a note that is only on this device, sign-out asks first; this proof keeps it.
  const signIn = page.getByRole("heading", { name: "Sign in" });
  const keep = page.getByRole("button", { name: "Keep and sign out" });
  await expect(signIn.or(keep)).toBeVisible({ timeout: 15_000 });
  if (await keep.isVisible()) await keep.click();
  await expect(signIn).toBeVisible({ timeout: 15_000 });
}
