// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1038: when the once-a-week "what went online" line on the chat screen may show again.
// The value is an ISO UTC instant (the end of the current week), written when the member
// dismisses or follows the line, or when the week held no questions. It is read BEFORE any
// fetch, so a dismissed or empty week makes no request on later chat loads. A second device
// or a zone change shifts it by hours at most, never re-showing the line mid-week.
// Blocked storage or an unparsable value reads as "not hidden". Per member: wiped at
// sign-out by `clientStateBoundary`.

const KEY = "lumogis:online-week-seen";

export function onlineLineHiddenNow(now: number = Date.now()): boolean {
  try {
    const raw = globalThis.localStorage?.getItem(KEY);
    if (!raw) return false;
    const until = Date.parse(raw);
    return Number.isFinite(until) && now < until;
  } catch {
    return false;
  }
}

export function hideOnlineLineUntil(untilIso: string): void {
  try {
    globalThis.localStorage?.setItem(KEY, untilIso);
  } catch {
    /* storage disabled — the line may show again on the next load, nothing worse */
  }
}

/** Remove the marker at sign-out (LUM-886): it describes the previous member's week. */
export function clearOnlineWeekSeen(): void {
  try {
    globalThis.localStorage?.removeItem(KEY);
  } catch {
    /* storage disabled — nothing to clear */
  }
}
