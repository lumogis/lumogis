// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Admin → Web search (LUM-56): says whether web search is on, and on a Release install turns
// it on and off with one click, the way the knowledge graph page does. The server computes the
// state and which buttons exist (`turn_on`, `turn_off`); the Web never derives either. Turn on
// opens a confirmation whose text is the disclosure in copy/disclosures.ts: what leaves the
// house is read before it is agreed to.

import { notifyDone } from "@/copy/feedback";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { cn } from "@/lib/utils";

import {
  disableWebSearch,
  enableWebSearch,
  fetchWebSearchStatus,
  isWebSearchTransient,
  WEB_SEARCH_POLL_MS,
  WEB_SEARCH_QUERY_KEY,
  type AdminWebSearchStatus,
  type WebSearchBlock,
  type WebSearchFailedCode,
} from "../../api/webSearch";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../components/ui/alert-dialog";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { WEB_SEARCH_DOCS_URL } from "../../copy/docLinks";
import { WEB_SEARCH_TURN_ON_DISCLOSURE } from "../../copy/disclosures";
import { describeError, type DescribedError } from "../../copy/errors";

type Tone = "ok" | "info" | "warn";

const HEADLINES: Record<AdminWebSearchStatus["state"], { text: string; tone: Tone }> = {
  on: { text: "Web search is on.", tone: "ok" },
  off: { text: "Web search is off.", tone: "info" },
  starting: { text: "Web search is starting. The first time can take a few minutes.", tone: "info" },
  stopping: { text: "Web search is turning off.", tone: "info" },
  start_failed: { text: "Web search could not be turned on.", tone: "warn" },
  stop_failed: { text: "Web search could not be turned off.", tone: "warn" },
  unreachable: { text: "Web search is on, but Lumogis cannot reach the search service.", tone: "warn" },
};

const FAILED_TEXT: Record<WebSearchFailedCode, string> = {
  compose_failed: "Docker could not start or stop the search service.",
  timeout: "It took too long, so Lumogis stopped waiting.",
  unreachable: "Lumogis could not reach its helper container.",
  busy: "Another part was changing at the same moment. Try again once it has finished.",
};

const BLOCK_TEXT: Partial<Record<WebSearchBlock, string>> = {
  checkout:
    "This Lumogis runs from a source checkout, so it cannot be changed from here. The steps are in the guide below.",
  compose_too_old:
    "This docker-compose.yml is older than your Lumogis and does not include web search. Download the docker-compose.yml of the release you run (keep your .env), then run docker compose up -d and reload this page.",
  stack_control_unreachable:
    "Lumogis cannot reach its helper (the stack control container), so it cannot turn web search on or off from here. Check that it is running (docker compose ps).",
  env_unwritable:
    "Lumogis cannot change its settings file (.env), so it cannot turn web search on or off from here.",
  busy: "Another part is changing right now. Wait for it to finish.",
};

const RESTART_NOTE = "Turning web search on or off restarts Lumogis for a moment, and open chats pause.";
const MEMORY_NOTE = "Uses about half a gigabyte of memory.";
const SETTINGS_NOT_WRITTEN =
  "Needs attention: Lumogis could not write the search service's settings file. Its log says why.";
const HOUSEHOLD_LEVEL_LEAD =
  "Members can't search yet: the household privacy level does not allow online lookups. Change it in ";
const TURN_OFF_CONFIRMATION = "Lumogis restarts for a moment and open chats pause. Members can no longer search the web.";

const ACTION_CODES = {
  busy: "Another part is starting or stopping. Wait for it to finish.",
  blocked: "Web search cannot be changed from here right now. See the note on this page.",
  needs_confirmation: "Confirm first that you have read what leaves this computer.",
} as const;

function actionError(e: unknown, action: string): DescribedError {
  return describeError(e, {
    action,
    codes: ACTION_CODES,
    statuses: { 403: "Admin role required." },
  });
}

function blockText(status: AdminWebSearchStatus): string | null {
  // "Already on" / "already off" are the headline's job; take the first block with words.
  for (const block of [status.turn_on.block, status.turn_off.block]) {
    const text = block ? BLOCK_TEXT[block] : undefined;
    if (text) return text;
  }
  return null;
}

export function AdminWebSearchView(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: WEB_SEARCH_QUERY_KEY,
    queryFn: () => fetchWebSearchStatus(client),
    // Keep polling through request errors: Core is recreated at the end of the sequence, so a
    // few requests fail before the new Core answers. `data` still holds the last answer.
    refetchInterval: (query) => {
      const data = query.state.data;
      return data && isWebSearchTransient(data.state) ? WEB_SEARCH_POLL_MS : false;
    },
  });
  const [confirmingOn, setConfirmingOn] = useState(false);
  const [confirmingOff, setConfirmingOff] = useState(false);
  const [message, setMessage] = useState<DescribedError | null>(null);

  const refresh = () => qc.invalidateQueries({ queryKey: WEB_SEARCH_QUERY_KEY });
  const enable = useMutation({
    mutationFn: () => enableWebSearch(client),
    onSuccess: () => {
      setMessage(null);
      notifyDone("Web search is starting.");
      setConfirmingOn(false);
      void refresh();
    },
    onError: (e) => {
      setConfirmingOn(false);
      setMessage(actionError(e, "turn web search on"));
      void refresh();
    },
  });
  const disable = useMutation({
    mutationFn: () => disableWebSearch(client),
    onSuccess: () => {
      setMessage(null);
      notifyDone("Web search is turning off.");
      setConfirmingOff(false);
      void refresh();
    },
    onError: (e) => {
      setConfirmingOff(false);
      setMessage(actionError(e, "turn web search off"));
      void refresh();
    },
  });

  const loadError = useMemo(
    () => (q.error ? describeError(q.error, { action: "load the web search status", statuses: { 403: "Admin role required." } }) : null),
    [q.error],
  );

  const status = q.data;
  const headline = status ? HEADLINES[status.state] : null;
  const busy = enable.isPending || disable.isPending;
  const restarting = q.isError && status !== undefined && isWebSearchTransient(status.state);
  const block = status ? blockText(status) : null;

  return (
    <div data-testid="web-search-page" className="min-w-0 max-w-full">
      <PageSection title="Status">
        {q.isPending ? (
          <LoadingPlaceholder label="Loading web search…">
            <SkeletonText lines={4} />
          </LoadingPlaceholder>
        ) : null}

        {q.isError && !status ? (
          <ErrorState
            message={loadError?.message ?? "Lumogis couldn't load the web search status."}
            details={loadError?.details}
            onRetry={() => void q.refetch()}
          />
        ) : null}

        {status && headline ? (
          <>
            <p
              role="status"
              data-tone={headline.tone}
              className={cn(
                "m-0 border-l-[3px] border-current pl-2 text-sm font-semibold",
                headline.tone === "ok" && "text-success",
                headline.tone === "info" && "text-accent-text",
                headline.tone === "warn" && "text-warning",
              )}
            >
              {headline.text}
            </p>
            <div className="mt-3 flex flex-col gap-2 text-sm">
              {restarting ? <p className="m-0">Lumogis is restarting. This page keeps checking.</p> : null}
              {status.failed_code !== null && (status.state === "start_failed" || status.state === "stop_failed") ? (
                <p className="m-0" data-testid="web-search-failed">
                  {FAILED_TEXT[status.failed_code]}
                </p>
              ) : null}
              {status.state !== "off" && !status.config_written ? (
                <p className="m-0 font-medium text-warning" data-testid="web-search-config-unwritten">
                  {SETTINGS_NOT_WRITTEN}
                </p>
              ) : null}
              {!status.household_level_allows ? (
                <p className="m-0" data-testid="web-search-level">
                  {HOUSEHOLD_LEVEL_LEAD}
                  <Link to="/settings/privacy" className="text-accent-text underline underline-offset-2">
                    Settings → Privacy
                  </Link>
                  .
                </p>
              ) : null}
              {block ? (
                <Alert role="note">
                  <AlertDescription>{block}</AlertDescription>
                </Alert>
              ) : null}
              <ErrorAlert error={message} />
              <p className="m-0 text-muted-foreground">{MEMORY_NOTE}</p>
              {status.turn_on.available || status.turn_off.available ? (
                <p className="m-0 text-muted-foreground" data-testid="web-search-restart-note">
                  {RESTART_NOTE}
                </p>
              ) : null}
            </div>

            {status.turn_on.available ? (
              <div className="mt-3">
                <Button
                  type="button"
                  onClick={() => {
                    setMessage(null);
                    setConfirmingOn(true);
                  }}
                  disabled={busy}
                >
                  {status.state === "start_failed" ? "Retry turn on" : "Turn on"}
                </Button>
              </div>
            ) : null}

            {status.turn_off.available ? (
              <div className="mt-3">
                <Button type="button" variant="outline" onClick={() => setConfirmingOff(true)} disabled={busy}>
                  {status.state === "stop_failed" ? "Retry turn off" : "Turn off"}
                </Button>
              </div>
            ) : null}
          </>
        ) : null}
      </PageSection>

      <p className="m-0 text-sm">
        <a
          href={WEB_SEARCH_DOCS_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="text-accent-text underline underline-offset-2"
        >
          Turn on web search (full steps)
        </a>
      </p>

      <AlertDialog open={confirmingOn} onOpenChange={setConfirmingOn}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Turn on web search?</AlertDialogTitle>
            <AlertDialogDescription>{WEB_SEARCH_TURN_ON_DISCLOSURE}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
            <AlertDialogAction disabled={busy} onClick={() => enable.mutate()}>
              Yes, turn on
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={confirmingOff} onOpenChange={setConfirmingOff}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Turn off web search?</AlertDialogTitle>
            <AlertDialogDescription>{TURN_OFF_CONFIRMATION}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
            <AlertDialogAction variant="destructiveSolid" disabled={busy} onClick={() => disable.mutate()}>
              Yes, turn off
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
