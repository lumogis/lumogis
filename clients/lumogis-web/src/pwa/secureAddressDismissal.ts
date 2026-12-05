// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-331 / LUM-988 — whether the person dismissed the "this Lumogis has a secure address"
// notice for one address. Device-local and kept on sign-out: it names the household's address,
// the same for every member. The notice writes it; the iPhone install sheet reads it (LUM-988,
// R10) so one prompt is shown, not two. Read and write live here, not in the component file,
// which may export only components (react-refresh/only-export-components).

export const SECURE_ADDRESS_NOTICE_DISMISS_KEY = "lumogis:secure-address-notice-dismissed";

/** True when the notice was dismissed for exactly this address on this device. */
export function secureAddressNoticeDismissedFor(url: string): boolean {
  try {
    return localStorage.getItem(SECURE_ADDRESS_NOTICE_DISMISS_KEY) === url;
  } catch {
    return false;
  }
}

/** Remember the dismissal for this address. Blocked storage: the caller hides it for this page view only. */
export function rememberSecureAddressNoticeDismissed(url: string): void {
  try {
    localStorage.setItem(SECURE_ADDRESS_NOTICE_DISMISS_KEY, url);
  } catch {
    /* storage blocked */
  }
}
