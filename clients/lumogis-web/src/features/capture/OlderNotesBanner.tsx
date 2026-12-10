// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The one-time offer for notes saved before notes went into chat by themselves (LUM-977 step 2b,
// D1). Shown only while some are waiting; online only.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { answerOlderNotes, describeCaptureError, getOlderNotes } from "../../api/captures";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { Button } from "../../components/ui/button";
import { notifyDone } from "../../copy/feedback";
import type { DescribedError } from "../../copy/errors";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { NOTES_LIST_KEY, OLDER_NOTES_KEY } from "./useNotesList";

export function OlderNotesBanner(): JSX.Element | null {
  const { client } = useAuth();
  const qc = useQueryClient();
  const online = useOnlineStatus();
  const [error, setError] = useState<DescribedError | null>(null);

  const offer = useQuery({
    queryKey: OLDER_NOTES_KEY,
    queryFn: () => getOlderNotes(client),
    enabled: online,
  });

  const answer = useMutation({
    mutationFn: (useInChat: boolean) => answerOlderNotes(client, useInChat),
    onSuccess: (_data, useInChat) => {
      setError(null);
      qc.setQueryData(OLDER_NOTES_KEY, { count: 0 });
      void qc.invalidateQueries({ queryKey: NOTES_LIST_KEY });
      if (useInChat) notifyDone("Older notes are going into chat.");
    },
    onError: (e) => setError(describeCaptureError(e, "answer this")),
  });

  const count = offer.data?.count ?? 0;
  if (!online || count <= 0) return null;

  return (
    <section
      data-testid="older-notes-banner"
      aria-label="Older notes"
      className="mb-4 rounded-lg border bg-muted/40 p-3"
    >
      <p className="m-0 text-sm">
        <strong>
          {count} older {count === 1 ? "note isn't" : "notes aren't"} in chat.
        </strong>{" "}
        They were saved before notes went into chat by themselves.
      </p>
      <div className="mt-2 flex flex-wrap gap-2">
        <Button type="button" size="sm" disabled={answer.isPending} onClick={() => answer.mutate(true)}>
          Use them in chat
        </Button>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={answer.isPending}
          onClick={() => answer.mutate(false)}
        >
          Keep them out
        </Button>
      </div>
      <ErrorAlert error={error} className="mt-2" />
    </section>
  );
}
