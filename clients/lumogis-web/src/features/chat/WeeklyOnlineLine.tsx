// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The once-a-week "what went online" line on the first chat screen of the week (LUM-1038, D10):
// last week's headline, a link to the page and a close button. It sits in `ChatHome`'s
// empty-thread slot and, for a reopened chat, above the composer; never in a temporary chat
// (the caller does not render it there). Hidden until the end of the current week once the
// member closes it or follows it, and for a week with no questions. Whether to ask at all is
// decided from the stored instant BEFORE any fetch, so a hidden week makes no request.

import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { MODELS_QUERY_KEY, type ModelsResponse } from "../../api/models";
import { getMyOnlineActivity, type OnlineActivityResponse } from "../../api/onlineActivity";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { Button } from "../../components/ui/button";
import { cleanedLine, headline, recordedSinceLine } from "../me/onlineActivityWords";
import { hideOnlineLineUntil, onlineLineHiddenNow } from "../me/onlineWeekSeen";

const WEEK_MS = 7 * 86_400_000;

/** The end of the current week: `week_end` of last week plus seven days. */
function hideUntil(resp: OnlineActivityResponse): string {
  return new Date(Date.parse(resp.week_end) + WEEK_MS).toISOString();
}

export function WeeklyOnlineLine(): JSX.Element | null {
  const { client } = useAuth();
  const user = useUser();
  const [hidden, setHidden] = useState<boolean>(() => onlineLineHiddenNow());

  const q = useQuery({
    queryKey: ["me", "online-activity", 1],
    queryFn: () => getMyOnlineActivity(client, 1),
    enabled: user !== null && !hidden,
    staleTime: 60 * 60_000,
  });
  const catalog = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => client.getJson<ModelsResponse>("/api/v1/models"),
    enabled: user !== null && !hidden,
    staleTime: 60_000,
  });

  const data = q.data;
  const idle = data !== undefined && data.online_questions + data.local_questions === 0;
  useEffect(() => {
    // A week with no questions has nothing to say; remember it so this week asks no more.
    if (data !== undefined && idle) hideOnlineLineUntil(hideUntil(data));
  }, [data, idle]);

  // Wait for the names too (a failed catalog just leaves the raw ids), so the line never
  // flashes a model id and then renames itself.
  if (hidden || data === undefined || idle || catalog.isPending) return null;

  const close = (): void => {
    hideOnlineLineUntil(hideUntil(data));
    setHidden(true);
  };
  const cleaned = cleanedLine(data);
  const since = recordedSinceLine(data);
  return (
    <p
      data-testid="weekly-online-line"
      className="m-0 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 text-center text-xs text-muted-foreground"
    >
      <span>
        {headline(data, catalog.data?.models ?? [])}
        {cleaned !== null ? ` ${cleaned}` : ""}
        {since !== null ? ` ${since}` : ""}
      </span>
      <Link to="/settings/online?week=1" onClick={close} className="underline underline-offset-2">
        See what went online
      </Link>
      <Button type="button" variant="ghost" size="icon-xs" aria-label="Hide until next week" onClick={close}>
        <X aria-hidden="true" />
      </Button>
    </p>
  );
}
