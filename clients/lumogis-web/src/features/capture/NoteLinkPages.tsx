// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What became of the page behind each link saved in a note (LUM-1102). Every state shown is the
// server's (`links` on the note's detail, `can_retry` included): this component never works out
// whether a page may be read again.

import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import {
  describeCaptureError,
  readNoteLink,
  type CaptureLinkSummary,
} from "../../api/captures";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { Button } from "../../components/ui/button";
import type { DescribedError } from "../../copy/errors";
import { ME_PRIVACY_PATH } from "../_shared/privacyBlockCopy";
import { LINK_MARK, LINK_READ_BUTTON, NOTHING_TO_READ, LINK_READING, LINK_WHY, reasonSentence } from "./noteLinkWords";
import { noteDetailKey } from "./useNotesList";

/** "2 Mar 2025", like the note card's dates. */
function shortPublished(iso: string): string {
  const d = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function ReadLine({ link }: { link: CaptureLinkSummary }): JSX.Element {
  const parts = [link.page_site, link.page_published ? shortPublished(link.page_published) : null].filter(
    (p): p is string => !!p,
  );
  return (
    <div className="min-w-0" data-testid="note-link-page" data-state="read">
      <p className="m-0 truncate text-sm font-medium">{link.page_title ?? link.page_site ?? link.url}</p>
      {parts.length > 0 ? <p className="m-0 truncate text-xs text-muted-foreground">{parts.join(" · ")}</p> : null}
    </div>
  );
}

function NotReadLine({
  link,
  busy,
  onRead,
}: {
  link: CaptureLinkSummary;
  busy: boolean;
  onRead: (link: CaptureLinkSummary) => void;
}): JSX.Element {
  const [open, setOpen] = useState(false);
  return (
    <div className="min-w-0" data-testid="note-link-page" data-state="not_read">
      <p className="m-0 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        <span data-testid="note-link-mark">{LINK_MARK}</span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-expanded={open}
          aria-controls={`link-why-${link.id}`}
          onClick={() => setOpen((v) => !v)}
        >
          {LINK_WHY}
        </Button>
        {link.can_retry ? (
          <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => onRead(link)}>
            {LINK_READ_BUTTON}
          </Button>
        ) : null}
      </p>
      {open ? (
        <p id={`link-why-${link.id}`} className="m-0 mt-1 text-xs text-muted-foreground" data-testid="note-link-why">
          {reasonSentence(link.reason)}
          {link.reason === "privacy_level" ? (
            <>
              {" "}
              <Link className="underline underline-offset-2" to={ME_PRIVACY_PATH}>
                Privacy settings
              </Link>
            </>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}

export function NoteLinkPages({
  captureId,
  links,
  disabled,
}: {
  captureId: string;
  links: CaptureLinkSummary[];
  /** Offline, or the screen is ahead of the server. */
  disabled?: boolean;
}): JSX.Element | null {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<DescribedError | null>(null);
  const [answer, setAnswer] = useState<string | null>(null);

  if (links.length === 0) return null;

  const read = async (link: CaptureLinkSummary): Promise<void> => {
    setBusyId(link.id);
    setError(null);
    setAnswer(null);
    try {
      const res = await readNoteLink(client, captureId, link.id);
      // The server may decline (a stale "can retry"): say so, never a silent button.
      if (res.status === "privacy_level") setAnswer(reasonSentence("privacy_level"));
      else if (res.status === "nothing_to_read") setAnswer(NOTHING_TO_READ);
      await qc.invalidateQueries({ queryKey: noteDetailKey(captureId) });
    } catch (e) {
      setError(describeCaptureError(e, "read this page"));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="flex flex-col gap-2 py-1" data-testid="note-link-pages">
      {links.map((link) =>
        link.state === "read" ? (
          <ReadLine key={link.id} link={link} />
        ) : link.state === "waiting" ? (
          <p key={link.id} className="m-0 text-sm text-muted-foreground" data-testid="note-link-page" data-state="waiting">
            {LINK_READING}
          </p>
        ) : (
          <NotReadLine
            key={link.id}
            link={link}
            busy={busyId === link.id || !!disabled}
            onRead={(l) => void read(l)}
          />
        ),
      )}
      {answer ? (
        <p className="m-0 text-xs text-muted-foreground" data-testid="note-link-answer">
          {answer}
        </p>
      ) : null}
      {error ? <ErrorAlert error={error} /> : null}
    </div>
  );
}
