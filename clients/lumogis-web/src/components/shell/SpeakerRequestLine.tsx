// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-907: a speaker waits for an admin's yes, said at the top of every page (ShellBanners),
// because a notification can get lost. Core lists only the requests this person may answer.

import { useQuery } from "@tanstack/react-query";
import { Link, useLocation } from "react-router-dom";

import { fetchOpenSpeakerRequests, OPEN_SPEAKER_REQUESTS_KEY } from "../../api/speaker";
import { useAuth } from "../../auth/AuthProvider";
import { LINE_LINK, LINE_TEXT } from "../../features/speaker/speakerCopy";
import { Alert, AlertTitle } from "../ui/alert";
import { throughShell } from "./plainClick";

/** A request lasts two minutes, so ten seconds is soon enough. Not asked in a hidden tab. */
const POLL_MS = 10_000;

export function SpeakerRequestLine({ onNavigate }: { onNavigate?: (href: string) => void }): JSX.Element | null {
  const { client, status, user } = useAuth();
  const { pathname } = useLocation();
  const enabled = status === "authenticated" && user?.role === "admin";
  const query = useQuery({
    queryKey: OPEN_SPEAKER_REQUESTS_KEY,
    queryFn: () => fetchOpenSpeakerRequests(client),
    enabled,
    refetchInterval: POLL_MS,
    refetchOnWindowFocus: "always",
    staleTime: 0,
    retry: false,
  });
  const first = query.data?.requests[0];
  // Never an old line: not after an error, not while offline. And not on a request page,
  // where it would push "Do it" down under a finger.
  if (!enabled || !first || query.isError || query.fetchStatus === "paused") return null;
  if (pathname.startsWith("/speaker/")) return null;

  const href = `/speaker/${encodeURIComponent(first.id)}`;

  return (
    <aside aria-label="Speaker request" data-testid="speaker-request-line">
      <Alert role="status" className="border-accent-text/30 bg-accent-soft/40">
        <AlertTitle>
          {LINE_TEXT}{" "}
          <Link to={href} onClick={throughShell(href, onNavigate)}>
            {LINE_LINK}
          </Link>
        </AlertTitle>
      </Alert>
    </aside>
  );
}
