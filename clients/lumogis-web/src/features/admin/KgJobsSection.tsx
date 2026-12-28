// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Knowledge graph → "Background checks" (LUM-960). When the weekly check
// and the duplicate search last ran, and a button to run the weekly check now. With
// the separate graph service (`service` mode) that service owns the weekly job, and
// Core passes the button's request on to it. With the mode unknown, neither the
// button nor the schedule line shows.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { notifyDone } from "@/copy/feedback";

import type { GraphModeToken } from "../../api/knowledgeGraph";
import {
  fetchKgJobStatus,
  KG_JOBS_QUERY_KEY,
  REVIEW_QUEUE_QUERY_KEY,
  runWeeklyCheck,
  type KgJobStatus,
} from "../../api/kgAdmin";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { describeError, type DescribedError } from "../../copy/errors";
import { help } from "../../copy/help";
import { formatDateTime } from "../../util/formatTimestamp";

const POLL_MS = 3_000;
/** After a start, keep asking this long: the run may not have written its row yet. */
const WATCH_MS = 20_000;

const lastRan = (iso: string | null): string => (iso ? formatDateTime(iso) : "not yet");

function duplicateSearchLine(dedup: KgJobStatus["deduplication"]): string {
  if (dedup.running) return "Duplicate search is running now";
  if (!dedup.last_run) return "Duplicate search last ran not yet";
  const when = formatDateTime(dedup.last_run);
  if (dedup.last_failed) return `Duplicate search failed ${when}. The reason is in the server log.`;
  const added = dedup.last_queued_for_review ?? 0;
  const questions = added === 1 ? "1 new question" : `${added || "no"} new questions`;
  return `Duplicate search last ran ${when}: ${questions}`;
}

export function KgJobsSection({ mode }: { mode: GraphModeToken | undefined }): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [message, setMessage] = useState<DescribedError | null>(null);

  const [watchUntil, setWatchUntil] = useState(0);

  const q = useQuery({
    queryKey: KG_JOBS_QUERY_KEY,
    queryFn: ({ signal }) => fetchKgJobStatus(client, signal),
    refetchInterval: (query) =>
      query.state.data?.deduplication.running || Date.now() < watchUntil ? POLL_MS : false,
  });
  const dedup = q.data?.deduplication;

  // A finished run may have added questions. A short one can end between two polls, so
  // a new last_run counts as well.
  const seen = useRef(dedup);
  useEffect(() => {
    const before = seen.current;
    seen.current = dedup;
    if (!before || !dedup) return;
    if ((before.running && !dedup.running) || before.last_run !== dedup.last_run) {
      void qc.invalidateQueries({ queryKey: REVIEW_QUEUE_QUERY_KEY });
    }
  }, [dedup, qc]);

  const run = useMutation({
    mutationFn: () => runWeeklyCheck(client),
    onSuccess: () => {
      setMessage(null);
      setWatchUntil(Date.now() + WATCH_MS);
      notifyDone("Weekly check started. It can take a few minutes.");
      void qc.invalidateQueries({ queryKey: KG_JOBS_QUERY_KEY });
    },
    onError: (e) =>
      setMessage(
        describeError(e, {
          action: "start the weekly check",
          statuses: { 409: "A duplicate search is already running. Try again when it finishes." },
          codes: {
            graph_unavailable:
              "The knowledge graph isn't answering. Check that it is running and try again.",
          },
        }),
      ),
  });

  return (
    <div data-testid="kg-jobs">
      <PageSection title="Background checks" info={help.knowledgeGraph.backgroundChecks}>
        {q.isPending ? (
          <LoadingPlaceholder label="Loading the checks…">
            <SkeletonText lines={3} />
          </LoadingPlaceholder>
        ) : null}
        {q.isError ? (
          <ErrorState
            message="Lumogis couldn't load the background checks."
            onRetry={() => void q.refetch()}
          />
        ) : null}
        {q.data && dedup ? (
          <div className="flex flex-col gap-2 text-sm">
            <p className="m-0">Weekly check last ran {lastRan(q.data.weekly_quality.last_run)}</p>
            <p className="m-0">{duplicateSearchLine(dedup)}</p>
            <p className="m-0">Catch-up last ran {lastRan(q.data.reconciliation.last_run)}</p>
          </div>
        ) : null}
        {mode ? (
          <p className="m-0 mt-3 text-sm">
            {mode === "service"
              ? "The knowledge graph runs this check every Sunday at 04:00 UTC."
              : "Lumogis runs this check every Sunday."}
          </p>
        ) : null}
        <ErrorAlert error={message} className="mt-3" />
        {mode ? (
          <div className="mt-3">
            <Button
              type="button"
              variant="outline"
              disabled={run.isPending || dedup?.running}
              onClick={() => run.mutate()}
            >
              Run the weekly check now
            </Button>
          </div>
        ) : null}
      </PageSection>
    </div>
  );
}
