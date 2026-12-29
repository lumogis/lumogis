// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// /speaker/:requestId (LUM-907, narrowed by LUM-1120): a speaker asked Lumogis to do something
// and an admin has to say yes. The request is shown with the words of what would be done; "Do it"
// runs it once. A speaker never hands a question to a phone, so this is the only kind of request.
// Core decides every state and every sentence of the result; this page only shows them.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { XIcon } from "lucide-react";
import { useState, type JSX } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";

import {
  approveSpeakerRequest,
  declineSpeakerRequest,
  fetchSpeakerRequest,
  OPEN_SPEAKER_REQUESTS_KEY,
  speakerRequestKey,
  type SpeakerRequestView,
} from "../../api/speaker";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { PageHeader } from "../../components/page/PageHeader";
import { Button } from "../../components/ui/button";
import { help } from "../../copy/help";
import { pageDocs } from "../../copy/helpDocs";
import { notifyDone } from "@/copy/feedback";
import { describeError, type DescribedError } from "../../copy/errors";
import {
  ACTION_DONE,
  ACTION_INTRO,
  CLOSE,
  DO_IT,
  DONT,
  READ_OUTSIDE_NOTE,
  SAID,
  STATE_LINES,
} from "./speakerCopy";

const CODES = {
  taken: "Someone else opened this.",
  expired: "This one has expired.",
  declined: "This one was turned down.",
  failed: "This one could not be sent on.",
  done: "This one is already done.",
  tampered: "This one changed after it was asked, so Lumogis did not do it.",
  off_limits: "Lumogis is not allowed to operate that.",
  is_off: "That's off already.",
  offline: "That device is offline.",
  house_off: "Home Assistant is switched off in Lumogis, so nothing was done. You can try again.",
  house_write_failed: "Lumogis couldn't reach Home Assistant. You can try again.",
  house_rejected: "Home Assistant refused it, so nothing was done.",
  house_write_unknown: "Home Assistant didn't answer in time. It may have been done, so Lumogis won't try again. Check the device.",
  speaker_unreachable: "Lumogis couldn't reach the speaker.",
} as const;

function failure(e: unknown, action: string): DescribedError {
  return describeError(e, { action, codes: CODES });
}

function Said({ view }: { view: SpeakerRequestView }): JSX.Element | null {
  if (!view.utterance) return null; // a recognised person's words are not kept
  return (
    <figure className="m-0 flex flex-col gap-1" data-testid="speaker-said">
      <figcaption className="text-sm text-muted-foreground">{SAID(view.speaker_label)}</figcaption>
      <blockquote className="m-0 border-l-2 border-border pl-3 text-base">{view.utterance}</blockquote>
    </figure>
  );
}

/** Leaves the page only; an open request stays open. */
function CloseButton(): JSX.Element {
  const navigate = useNavigate();
  // "default" is the first page of this visit (a notification, a typed address): nothing to go back to.
  const cameFromInside = useLocation().key !== "default";
  return (
    <Button
      type="button"
      variant="outline"
      onClick={() => (cameFromInside ? navigate(-1) : navigate("/chat", { replace: true }))}
    >
      <XIcon aria-hidden="true" />
      {CLOSE}
    </Button>
  );
}

export function SpeakerRequestPage(): JSX.Element {
  const { requestId = "" } = useParams();
  // A new page for each request, so one request's result or error never shows on another's.
  return <SpeakerRequestCard key={requestId} requestId={requestId} />;
}

function SpeakerRequestCard({ requestId }: { requestId: string }): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: speakerRequestKey(requestId),
    queryFn: () => fetchSpeakerRequest(client, requestId),
    enabled: requestId !== "",
  });
  const [error, setError] = useState<DescribedError | null>(null);
  const [result, setResult] = useState<{ words: string; partial: boolean } | null>(null);

  const refresh = (): void => {
    void qc.invalidateQueries({ queryKey: speakerRequestKey(requestId) });
    void qc.invalidateQueries({ queryKey: OPEN_SPEAKER_REQUESTS_KEY });
  };

  const approve = useMutation({
    mutationFn: () => approveSpeakerRequest(client, requestId),
    onSuccess: ({ words, partial = false }) => {
      setError(null);
      setResult({ words: partial ? words : ACTION_DONE, partial });
      if (!partial) notifyDone(ACTION_DONE);
      refresh();
    },
    onError: (e) => {
      setError(failure(e, "do that"));
      refresh();
    },
  });
  const decline = useMutation({
    mutationFn: () => declineSpeakerRequest(client, requestId),
    onSuccess: () => {
      setError(null);
      refresh();
    },
    onError: (e) => {
      setError(failure(e, "turn that down"));
      refresh();
    },
  });

  if (q.isPending) {
    return (
      <div className="flex flex-col gap-4">
        <div className="flex justify-end">
          <CloseButton />
        </div>
        <LoadingPlaceholder label="Loading…">
          <SkeletonText lines={4} />
        </LoadingPlaceholder>
      </div>
    );
  }
  if (q.isError || !q.data) {
    const gone = describeError(q.error, { action: "open this", statuses: { 404: "This isn't there, or it isn't for you." } });
    // A request that is not there, or not for this member, will not appear on a retry.
    return (
      <div className="flex flex-col gap-4">
        <div className="flex justify-end">
          <CloseButton />
        </div>
        <ErrorState
          message={gone.message}
          details={gone.details}
          onRetry={gone.status === 404 ? undefined : () => void q.refetch()}
        />
      </div>
    );
  }

  const view = q.data;
  const busy = approve.isPending || decline.isPending;
  const open = view.state === "open";
  const stateLine = STATE_LINES[view.state];

  return (
    <div className="flex flex-col gap-4" data-testid="speaker-request" data-state={view.state}>
      <PageHeader
        title="A speaker asked for something"
        info={help.speakerRequest.about}
        docs={pageDocs("homeAssistant")}
        action={<CloseButton />}
      />
      <PageSection title="What was said">
        {open ? <p className="mt-0 text-sm text-muted-foreground">{ACTION_INTRO}</p> : null}
        {open || view.state === "claimed" || view.state === "done" ? <Said view={view} /> : null}
        {open ? (
          <p className="mb-0 mt-3 text-base" data-testid="speaker-action-words">
            {view.action_words}
          </p>
        ) : null}
        {open && view.devices?.length ? (
          <ul className="mb-0 mt-2 pl-5 text-sm" data-testid="speaker-devices">
            {view.devices.map((d) => (
              <li key={d.name}>
                {d.name}: {d.change}
              </li>
            ))}
          </ul>
        ) : null}
        {open && view.reason === "read_outside" ? (
          <p className="mb-0 mt-2 text-sm text-warning" data-testid="speaker-read-outside">
            {READ_OUTSIDE_NOTE}
          </p>
        ) : null}
        {stateLine ? (
          <p role="status" className="mb-0 mt-3 text-sm" data-testid="speaker-state-line">
            {stateLine}
          </p>
        ) : null}
        {result ? (
          <p
            role="status"
            className={`mb-0 mt-3 text-sm font-semibold ${result.partial ? "text-warning" : "text-success"}`}
          >
            {result.words}
          </p>
        ) : null}
      </PageSection>

      <ErrorAlert error={error} />

      {open ? (
        <div className="flex flex-wrap gap-2">
          <Button type="button" disabled={busy} onClick={() => approve.mutate()}>
            {DO_IT}
          </Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => decline.mutate()}>
            {DONT}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
