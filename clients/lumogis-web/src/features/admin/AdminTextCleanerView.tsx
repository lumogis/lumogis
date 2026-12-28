// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Text cleaner (LUM-1124, admin): says whether the text cleaner is on, and
// on a Release install turns it on and off, the way the web search page does. The server
// computes the state and which buttons exist. Nothing leaves this computer when it is on, so
// Turn on asks about the memory and the download, not about sending anything.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  fetchTextCleanerStatus,
  setTextCleaner,
  TEXT_CLEANER_POLL_MS,
  TEXT_CLEANER_QUERY_KEY,
  type AdminTextCleanerStatus,
  type TextCleanerFailedCode,
  type TextCleanerState,
} from "../../api/textCleaner";
import { isWebSearchTransient as isTransient } from "../../api/webSearch";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Alert, AlertDescription } from "../../components/ui/alert";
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
import { Button } from "../../components/ui/button";
import { TEXT_CLEANER_DOCS_URL } from "../../copy/docLinks";
import { describeError, type DescribedError } from "../../copy/errors";
import { notifyDone } from "../../copy/feedback";
import { cn } from "../../lib/utils";

const TONES = { ok: "text-success", info: "text-accent-text", warn: "text-warning" } as const;

const HEADLINES: Record<TextCleanerState, { text: string; tone: keyof typeof TONES }> = {
  on: { text: "The text cleaner is on.", tone: "ok" },
  off: { text: "The text cleaner is off.", tone: "info" },
  starting: { text: "The text cleaner is starting. The first time can take several minutes.", tone: "info" },
  stopping: { text: "The text cleaner is turning off.", tone: "info" },
  start_failed: { text: "The text cleaner could not be turned on.", tone: "warn" },
  stop_failed: { text: "The text cleaner could not be turned off.", tone: "warn" },
  unreachable: { text: "The text cleaner is on, but Lumogis cannot reach it.", tone: "warn" },
};

const FAILED_TEXT: Record<TextCleanerFailedCode, string> = {
  compose_failed: "Docker could not start or stop the text cleaner.",
  timeout: "It took too long, so Lumogis stopped waiting.",
  unreachable: "Lumogis could not reach its helper container.",
  busy: "Another part was changing at the same moment. Try again once it has finished.",
};

/** Why a button is missing, in words. "Already on" and "already off" are the headline's job. */
function blockText(status: AdminTextCleanerStatus): string | null {
  for (const block of [status.turn_on.block, status.turn_off.block]) {
    switch (block) {
      case "checkout":
        return "This Lumogis runs from a source checkout, so it cannot be changed from here. The steps are in the guide below.";
      case "compose_too_old":
        return "This docker-compose.yml is older than your Lumogis and does not include the text cleaner. Download the docker-compose.yml of the release you run (keep your .env), then run docker compose up -d and reload this page.";
      case "stack_control_unreachable":
        return "Lumogis cannot reach its helper (the stack control container), so it cannot turn the text cleaner on or off from here. Check that it is running (docker compose ps).";
      case "env_unwritable":
        return "Lumogis cannot change its settings file (.env), so it cannot turn the text cleaner on or off from here.";
      case "busy":
        // While this part itself changes, the headline says it.
        if (isTransient(status.state)) return null;
        return "Another part is changing right now. Wait for it to finish.";
      case "low_memory":
        return `The text cleaner needs a computer with ${status.needs_memory_gb} GB of memory. This one has ${status.has_memory_gb ?? "less"}${status.has_memory_gb === null ? "" : " GB"}.`;
      case "memory_unknown":
        return `The text cleaner needs a computer with ${status.needs_memory_gb} GB of memory, and Lumogis cannot read how much this one has.`;
    }
  }
  return null;
}

const CONFIRM = {
  on: {
    title: "Turn on the text cleaner?",
    text: "It downloads about 2.5 GB and then keeps about 4 GB of memory in use. Lumogis restarts for a moment and open chats pause. It is needed for the privacy level Online AI, cleaned.",
    yes: "Yes, turn on",
  },
  off: {
    title: "Turn off the text cleaner?",
    text: "Lumogis restarts for a moment and open chats pause.",
    yes: "Yes, turn off",
  },
} as const;

export function AdminTextCleanerView(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: TEXT_CLEANER_QUERY_KEY,
    queryFn: () => fetchTextCleanerStatus(client),
    // Polls through request errors: Core restarts at the end, and `data` keeps the last answer.
    refetchInterval: (query) =>
      query.state.data && isTransient(query.state.data.state) ? TEXT_CLEANER_POLL_MS : false,
  });
  const [confirming, setConfirming] = useState<"on" | "off" | null>(null);
  const [message, setMessage] = useState<DescribedError | null>(null);

  const change = useMutation({
    mutationFn: (to: "on" | "off") => setTextCleaner(client, to === "on"),
    onSuccess: (_answer, to) => {
      setMessage(null);
      notifyDone(to === "on" ? "The text cleaner is starting." : "The text cleaner is turning off.");
    },
    onError: (e, to) =>
      setMessage(
        describeError(e, {
          action: `turn the text cleaner ${to}`,
          codes: {
            busy: "Another part is starting or stopping. Wait for it to finish.",
            blocked: "The text cleaner cannot be changed from here right now. See the note on this page.",
          },
          statuses: { 403: "Admin role required." },
        }),
      ),
    onSettled: () => {
      setConfirming(null);
      void qc.invalidateQueries({ queryKey: TEXT_CLEANER_QUERY_KEY });
    },
  });

  const status = q.data;
  if (!status) {
    if (q.isPending) {
      return (
        <LoadingPlaceholder label="Loading the text cleaner…">
          <SkeletonText lines={4} />
        </LoadingPlaceholder>
      );
    }
    const loadError = describeError(q.error, {
      action: "load the text cleaner status",
      statuses: { 403: "Admin role required." },
    });
    return <ErrorState message={loadError.message} details={loadError.details} onRetry={() => void q.refetch()} />;
  }

  const headline = HEADLINES[status.state];
  const block = blockText(status);
  const failed = status.state === "start_failed" || status.state === "stop_failed";
  const ask = (to: "on" | "off") => {
    setMessage(null);
    setConfirming(to);
  };
  return (
    <div data-testid="text-cleaner-page" className="min-w-0 max-w-full">
      <PageSection title="Status">
        <p
          role="status"
          data-tone={headline.tone}
          className={cn("m-0 border-l-[3px] border-current pl-2 text-sm font-semibold", TONES[headline.tone])}
        >
          {headline.text}
        </p>
        <div className="mt-3 flex flex-col gap-2 text-sm">
          {q.isError && isTransient(status.state) ? (
            <p className="m-0">Lumogis is restarting. This page keeps checking.</p>
          ) : null}
          {failed && status.failed_code !== null ? <p className="m-0">{FAILED_TEXT[status.failed_code]}</p> : null}
          {block ? (
            <Alert role="note">
              <AlertDescription>{block}</AlertDescription>
            </Alert>
          ) : null}
          <ErrorAlert error={message} />
          <p className="m-0 text-muted-foreground">Uses about 4 GB of memory while it is on.</p>
        </div>
        {status.turn_on.available || status.turn_off.available ? (
          <div className="mt-3 flex flex-wrap gap-2">
            {status.turn_on.available ? (
              <Button type="button" onClick={() => ask("on")} disabled={change.isPending}>
                {status.state === "start_failed" ? "Retry turn on" : "Turn on"}
              </Button>
            ) : null}
            {status.turn_off.available ? (
              <Button type="button" variant="outline" onClick={() => ask("off")} disabled={change.isPending}>
                {status.state === "stop_failed" ? "Retry turn off" : "Turn off"}
              </Button>
            ) : null}
          </div>
        ) : null}
      </PageSection>

      <p className="m-0 text-sm">
        <a
          href={TEXT_CLEANER_DOCS_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="text-accent-text underline underline-offset-2"
        >
          Turn on the text cleaner (full steps)
        </a>
      </p>

      {(["on", "off"] as const).map((to) => (
        <AlertDialog key={to} open={confirming === to} onOpenChange={(open) => setConfirming(open ? to : null)}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{CONFIRM[to].title}</AlertDialogTitle>
              <AlertDialogDescription>{CONFIRM[to].text}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={change.isPending}>Cancel</AlertDialogCancel>
              <AlertDialogAction
                variant={to === "off" ? "destructiveSolid" : undefined}
                disabled={change.isPending}
                onClick={() => change.mutate(to)}
              >
                {CONFIRM[to].yes}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      ))}
    </div>
  );
}
