// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// **Learn from this note** (LUM-977 step 4): picks out who and what the note mentions and adds
// them to What Lumogis knows, in the background. The state shown is the server's `learn_status`;
// this component never works out "changed" itself.

import { useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { useEffect, useState } from "react";

import {
  describeCaptureError,
  learnCapture,
  type CaptureDetail,
  type NoteLearnStatus,
} from "../../api/captures";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { Button } from "../../components/ui/button";
import type { DescribedError } from "../../copy/errors";
import { noteDetailKey } from "./useNotesList";

const COPY: Record<NoteLearnStatus, { text: string; button: string | null }> = {
  never: {
    text: "Adds the people, organisations, projects and ideas in this note to What Lumogis knows.",
    button: "Learn from this note",
  },
  learning: { text: "", button: "Learning…" },
  learned: { text: "Lumogis learned from this note.", button: null },
  changed: { text: "Changed since Lumogis learned from it", button: "Learn again" },
  failed: { text: "Lumogis couldn't learn from this note.", button: "Try again" },
};

/** Answers that are not a state of the note: said under the control, the button stays. */
const ANSWER_COPY = {
  unavailable: "Learn isn't available: no AI model on this Lumogis is allowed to read notes.",
  empty: "Add some words first.",
} as const;

export function NoteLearnControl({
  captureId,
  status,
  disabled,
  onAsked,
}: {
  captureId: string;
  status: NoteLearnStatus;
  /** Offline, or the screen is ahead of the server. */
  disabled?: boolean;
  /** A job is queued (or already done): the editor must follow the note's detail. */
  onAsked: () => void;
}): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState<keyof typeof ANSWER_COPY | null>(null);
  const [error, setError] = useState<DescribedError | null>(null);

  useEffect(() => {
    setAnswer(null);
    setError(null);
  }, [status]);

  const learn = async (): Promise<void> => {
    setBusy(true);
    setAnswer(null);
    setError(null);
    try {
      const res = await learnCapture(client, captureId);
      if (res.status === "unavailable" || res.status === "empty") {
        setAnswer(res.status);
        return;
      }
      onAsked();
      const key = noteDetailKey(captureId);
      if (res.status !== "up_to_date") {
        qc.setQueryData<CaptureDetail>(key, (d) => (d ? { ...d, learn_status: "learning" } : d));
      }
      await qc.invalidateQueries({ queryKey: key });
    } catch (e) {
      setError(describeCaptureError(e, "learn from this note"));
    } finally {
      setBusy(false);
    }
  };

  const { text, button } = COPY[status];
  const learning = status === "learning";
  return (
    <div className="py-2" data-testid="note-learn">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 flex-1">
          {status === "learned" ? (
            <span className="inline-flex items-center gap-1 text-sm font-medium">
              <Check aria-hidden="true" className="size-4" />
              Learned
            </span>
          ) : null}
          <p role="status" className="m-0 text-xs text-muted-foreground" data-testid="note-learn-text">
            {text}
          </p>
        </div>
        {button ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={disabled || busy || learning}
            onClick={() => void learn()}
          >
            {button}
          </Button>
        ) : null}
      </div>
      {answer ? (
        <p role="alert" className="m-0 mt-1 text-xs text-muted-foreground" data-testid="note-learn-answer">
          {ANSWER_COPY[answer]}
        </p>
      ) : null}
      <ErrorAlert error={error} className="mt-2" />
    </div>
  );
}
