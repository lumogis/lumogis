// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A sign-out Core never received (LUM-933). The refresh cookie is HttpOnly, so only Core can
// remove it: until `/logout` has answered, the next page load or refresh would sign the member
// who left back in. The mark is shared by this browser's tabs and survives reloads. While it is
// set, `ApiClient.refreshSession` sends the sign-out first and restores nothing if it cannot.
// A deliberate new sign-in drops it. Without browser storage there is no mark.

export const SIGN_OUT_PENDING_KEY = "lumogis:sign-out-pending";

/** D16: the server half of logout is bounded so a hung Core cannot leave "Sign out" dead. */
const LOGOUT_POST_TIMEOUT_MS = 3000;

export function isSignOutPending(): boolean {
  try {
    return globalThis.localStorage.getItem(SIGN_OUT_PENDING_KEY) !== null;
  } catch {
    return false;
  }
}

export function clearPendingSignOut(): void {
  try {
    globalThis.localStorage.removeItem(SIGN_OUT_PENDING_KEY);
  } catch {
    /* storage disabled */
  }
}

/** Set the mark: a member has asked to leave and Core has not confirmed it yet. */
export function markSignOutPending(): void {
  try {
    globalThis.localStorage.setItem(SIGN_OUT_PENDING_KEY, "1");
  } catch {
    /* storage disabled */
  }
}

/**
 * `POST /auth/logout`. The mark is set before it goes out (the page may close while it runs)
 * and removed only on success or 401. Resolves true then. Never throws.
 */
export async function sendSignOut(fetchImpl: typeof fetch, url = "/api/v1/auth/logout"): Promise<boolean> {
  markSignOutPending();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), LOGOUT_POST_TIMEOUT_MS);
  try {
    const res = await fetchImpl(url, { method: "POST", credentials: "include", signal: controller.signal });
    if (!res.ok && res.status !== 401) return false;
    clearPendingSignOut();
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}
