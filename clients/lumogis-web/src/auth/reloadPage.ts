// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

/**
 * Hide what is on screen, then load the page again. Hiding comes first so nothing of the
 * previous member is painted while the reload starts. Its own module so tests can stub it.
 */
export function hideAndReload(): void {
  document.documentElement.style.visibility = "hidden";
  window.location.reload();
}
