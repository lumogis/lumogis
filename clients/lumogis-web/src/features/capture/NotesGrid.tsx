// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The notes grid (LUM-977 step 2b): CSS-columns masonry. Pinned notes sit above the others, with
// headings only when something is pinned. In each section, notes kept on this device without a
// loaded server copy come first, then server notes in server order; a server note with an unsent
// edit row shows the row's words and **Not synced**. Server pages are de-duplicated by id (offset
// paging over the edit time repeats a note edited meanwhile). A search shows its matches here too.
// No card is drawn until this device's notes have been read (`deviceLoaded`), so a note with an
// unsent edit never shows the server's words first (ADR 326); until then the grid is the empty
// "still loading" one.

import { useId, useMemo } from "react";

import type { CaptureListItem } from "../../api/captures";
import { EmptyState } from "../../components/page/EmptyState";
import { Button } from "../../components/ui/button";
import type { DeviceNote } from "../../pwa/captureOutbox";
import { NoteCard } from "./NoteCard";
import { buildGridNotes, type NoteSummary } from "./noteSummary";

export interface NotesGridProps {
  /** Rows with unsent content (new or edit). */
  deviceNotes: DeviceNote[];
  /**
   * This device's notes have been read (or the read failed). Until then no card is drawn, so a
   * note with an unsent edit never shows the server's words first (ADR 326).
   */
  deviceLoaded: boolean;
  /** Every loaded server page, flattened. */
  serverNotes: CaptureListItem[];
  hasNextPage: boolean;
  loadingMore: boolean;
  onLoadMore: () => void;
  /** Offline with no list data yet (the query is paused, not failed). */
  offlineNoData: boolean;
  /** The list has answered (or failed): used to tell "empty" from "still loading". */
  listSettled: boolean;
  /** The words searched for, when the grid shows search results. */
  searchQuery?: string;
  onOpen: (note: NoteSummary) => void;
  onNew: () => void;
}

function Section({
  heading,
  notes,
  onOpen,
}: {
  heading: string | null;
  notes: NoteSummary[];
  onOpen: (note: NoteSummary) => void;
}): JSX.Element | null {
  const id = useId();
  if (notes.length === 0) return null;
  return (
    <section aria-labelledby={heading ? id : undefined}>
      {/* Above the columns: a heading inside them would break across columns. */}
      {heading ? (
        <h2 id={id} className="m-0 mb-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
          {heading}
        </h2>
      ) : null}
      <div className="columns-2 gap-3 sm:columns-3 lg:columns-4">
        {notes.map((n) => (
          <NoteCard key={n.key} note={n} onOpen={onOpen} />
        ))}
      </div>
    </section>
  );
}

export function NotesGrid({
  deviceNotes,
  deviceLoaded,
  serverNotes,
  hasNextPage,
  loadingMore,
  onLoadMore,
  offlineNoData,
  listSettled,
  searchQuery,
  onOpen,
  onNew,
}: NotesGridProps): JSX.Element {
  const { pinned, others } = useMemo(
    () => (deviceLoaded ? buildGridNotes(deviceNotes, serverNotes) : { pinned: [], others: [] }),
    [deviceLoaded, deviceNotes, serverNotes],
  );
  const none = pinned.length === 0 && others.length === 0;

  if (deviceLoaded && none && !offlineNoData && listSettled) {
    if (searchQuery) {
      return (
        <p className="m-0 text-sm text-muted-foreground" role="status" data-testid="notes-no-match">
          No notes match &ldquo;{searchQuery}&rdquo;
        </p>
      );
    }
    return (
      <EmptyState
        title="No notes yet"
        helperText="Write a note, or add a photo or a voice recording. Notes save as you type."
        actions={[{ label: "Write a note", onClick: onNew, primary: true }]}
      />
    );
  }

  return (
    <div data-testid="notes-grid">
      {offlineNoData ? (
        <p className="mb-3 text-sm text-muted-foreground" data-testid="notes-offline">
          Your notes show here when you&apos;re back online.
        </p>
      ) : null}
      <Section heading={pinned.length > 0 ? "Pinned" : null} notes={pinned} onOpen={onOpen} />
      <Section heading={pinned.length > 0 ? "Others" : null} notes={others} onOpen={onOpen} />
      {deviceLoaded && hasNextPage ? (
        <div className="mt-2 flex justify-center">
          <Button type="button" variant="outline" disabled={loadingMore} onClick={onLoadMore}>
            {loadingMore ? "Loading…" : "Load more"}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
