// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The week and zone of the What went online page live in its address (LUM-1038): `?week=1` is
// last week (what the Monday notification and the chat line link to); a `tz` in the address
// replaces the browser zone so a pushed link shows the weeks the push counted (D12). Opened
// from the Settings menu there is neither, and the page shows this week so far (D11).

import { useSearchParams } from "react-router-dom";

export interface OnlineWeekParams {
  week: 0 | 1;
  /** A zone the address names, or undefined (the API client then sends the browser's). */
  tz: string | undefined;
  setWeek: (next: 0 | 1) => void;
}

export function useOnlineWeekParams(): OnlineWeekParams {
  const [params, setParams] = useSearchParams();
  const week = params.get("week") === "1" ? 1 : 0;
  const tz = params.get("tz") ?? undefined;
  const setWeek = (next: 0 | 1): void => {
    setParams(
      (prev) => {
        const out = new URLSearchParams(prev);
        out.set("week", String(next));
        return out;
      },
      { replace: true },
    );
  };
  return { week, tz, setWeek };
}
