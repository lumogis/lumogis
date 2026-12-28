// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Notes group on the Search page (LUM-977): the same notes search as the Notes page (the
// member's own notes, part of a word, ADR 327), shown apart from the document results and never
// ranked with them. The top few matches open their note; Show all in Notes opens the Notes page
// on the same words. Offline, or after a failed search, only this device's notes are searched.
// No row is drawn until this device's notes have been read (ADR 326: an unsent edit never shows
// the server's words first), nor while the answer for the current words is still on its way.

import { Link } from "react-router-dom";

import { useAuth } from "../../auth/AuthProvider";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { buildGridNotes, firstLine, MARK_LABEL, noteLabel } from "./noteSummary";
import { useDeviceNotes } from "./useDeviceNotes";
import { noteSearchView, searchTerm, useNotesSearch } from "./useNotesSearch";

/** How many matching notes the Search page shows; the rest are a tap away in Notes. */
export const SEARCH_NOTES_SHOWN = 5;

const HINT = "m-0 text-sm text-muted-foreground";

function NotesMatches({ term, limit }: { term: string; limit: number }): JSX.Element | null {
  const { client, user } = useAuth();
  const online = useOnlineStatus();
  const device = useDeviceNotes(user?.id ?? "");
  const search = useNotesSearch(client, term);
  const view = noteSearchView({ q: term, online, search, devicePending: device.pending });

  // After a failure this device's matches still show (as on the Notes page); "No notes match."
  // only once the search has answered.
  const ready = view.settled && device.loaded;
  const showRows = (view.settled || view.failed) && device.loaded;
  const { pinned, others } = buildGridNotes(view.deviceMatches, view.found);
  const notes = showRows ? [...pinned, ...others].slice(0, limit) : [];

  return (
    <>
      {view.offline ? (
        <p className={HINT} role="status" data-testid="search-notes-offline">
          Searching notes on this device only.
        </p>
      ) : null}
      {view.failed ? (
        <div className="flex flex-wrap items-center gap-2" role="alert" data-testid="search-notes-error">
          <p className="m-0 text-sm">Notes couldn&apos;t be searched right now.</p>
          <Button type="button" size="sm" variant="outline" onClick={() => void search.refetch()}>
            Try again
          </Button>
        </div>
      ) : null}
      {ready && notes.length === 0 ? <p className={HINT}>No notes match.</p> : null}
      {notes.length > 0 ? (
        <>
          <ul className="m-0 list-none space-y-2 p-0" role="list" aria-label="Matching notes">
            {notes.map((note) => {
              const label = noteLabel(note);
              const line = note.title.trim() ? firstLine(note.text) : "";
              return (
                <li key={note.key} className="min-w-0">
                  <Link
                    to={note.href}
                    className="block min-w-0 space-y-1 rounded-lg border border-border bg-card p-3 text-card-foreground no-underline hover:bg-accent/40 pointer-coarse:min-h-[44px]"
                  >
                    <span className="block text-sm font-medium break-words">{label}</span>
                    {line ? <span className="block text-sm text-muted-foreground break-words">{line}</span> : null}
                    {note.pending ? (
                      <Badge variant="outline" className="mt-1">
                        {MARK_LABEL.not_synced}
                      </Badge>
                    ) : null}
                  </Link>
                </li>
              );
            })}
          </ul>
          <Link
            to={`/capture?q=${encodeURIComponent(term)}`}
            className="inline-flex min-h-9 items-center text-sm text-accent-text underline underline-offset-2 pointer-coarse:min-h-[44px]"
          >
            Show all in Notes
          </Link>
        </>
      ) : null}
    </>
  );
}

/** `query` is the Search page's debounced words. */
export function NotesSearchGroup({
  query,
  limit = SEARCH_NOTES_SHOWN,
}: {
  query: string;
  limit?: number;
}): JSX.Element {
  const term = searchTerm(query);
  return (
    <section aria-label="Note results" className="min-w-0 space-y-3">
      <h2 className="m-0 text-base font-semibold">Notes</h2>
      {term ? (
        <NotesMatches term={term} limit={limit} />
      ) : query.trim() ? (
        <p className={HINT}>Type at least 2 letters to search notes.</p>
      ) : (
        <p className={HINT}>Type to search your notes.</p>
      )}
    </section>
  );
}
