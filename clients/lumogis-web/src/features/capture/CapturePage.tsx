// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// /capture (LUM-977 step 2b): your notes as a grid of cards with a + button. The Compose, Inbox,
// Outbox and Archive tabs are gone; a note is written in the editor and saves itself. A search box
// above the grid shows the matching notes in the same grid (step 3).

import { Plus } from "lucide-react";
import { useEffect } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { useAuth } from "../../auth/AuthProvider";
import { ErrorState } from "../../components/page/ErrorState";
import { PageHeader } from "../../components/page/PageHeader";
import { Button } from "../../components/ui/button";
import { help } from "../../copy/help";
import { pageDocs } from "../../copy/helpDocs";
import { describeCaptureError } from "../../api/captures";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { LegacyDeviceNotes } from "./LegacyDeviceNotes";
import { NotesGrid } from "./NotesGrid";
import { NotesSearchBox } from "./NotesSearchBox";
import { OlderNotesBanner } from "./OlderNotesBanner";
import type { NoteSummary } from "./noteSummary";
import { focusKeyboardProxy } from "./plusFocus";
import { shareSeed } from "./sharePrefill";
import { useDeviceNotes } from "./useDeviceNotes";
import { useNotesList } from "./useNotesList";
import { matchesDeviceNote, searchTerm, useNotesSearch } from "./useNotesSearch";

export function CapturePage(): JSX.Element {
  const { client, user } = useAuth();
  const ownerId = user?.id ?? "";
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const online = useOnlineStatus();
  const device = useDeviceNotes(ownerId);
  const list = useNotesList(client);
  const q = searchTerm(searchParams.get("q"));
  const search = useNotesSearch(client, q);

  // A share opens a new note in the editor, filled in. The query string goes with the replace.
  useEffect(() => {
    const seed = shareSeed(searchParams);
    if (!seed) return;
    navigate("/capture/new", { replace: true, state: { seed } });
  }, [searchParams, navigate]);

  const listNotes = list.data?.pages.flatMap((p) => p.captures) ?? [];
  const offlineNoData = !list.data && (list.fetchStatus === "paused" || (!online && !list.isError));
  const listSettled = list.isSuccess || list.isError || offlineNoData;

  // While searching: the server's matches, plus this device's matching notes and the unsent edits
  // of matched ones. Offline (or after a failed search) only this device's notes are searched.
  const searchOffline = !online || (q !== "" && search.fetchStatus === "paused");
  const found = q && !searchOffline ? (search.data?.pages.flatMap((p) => p.captures) ?? []) : [];
  const foundIds = new Set(found.map((c) => c.id));
  const deviceMatches = q
    ? device.pending.filter(
        (r) => matchesDeviceNote(r, q) || (!!r.server_capture_id && foundIds.has(r.server_capture_id)),
      )
    : [];
  const searchFailed = !!q && !searchOffline && search.isError;
  const searchSettled = searchOffline || (search.isSuccess && !search.isPlaceholderData);

  const openNew = (): void => {
    focusKeyboardProxy();
    navigate("/capture/new");
  };
  const open = (note: NoteSummary): void => {
    void navigate(note.href);
  };

  return (
    <div data-testid="capture-page" className="flex min-h-[60vh] flex-col">
      <PageHeader
        title="Notes"
        info={help.capture.about}
        docs={pageDocs("capture")}
        description="Write a note. Lumogis can use it in chat as soon as it's saved."
      />

      <OlderNotesBanner />
      <LegacyDeviceNotes rows={device.legacy} ownerId={ownerId} onChanged={() => void device.refresh()} />

      <NotesSearchBox />

      {q ? (
        <div className="flex-1">
          {searchOffline ? (
            <p className="m-0 mb-3 text-sm text-muted-foreground" role="status" data-testid="notes-search-offline">
              Searching notes on this device only.
            </p>
          ) : null}
          {searchFailed ? (
            <div className="mb-3 flex flex-wrap items-center gap-2" role="alert" data-testid="notes-search-error">
              <p className="m-0 text-sm">Search isn&apos;t available right now.</p>
              <Button type="button" size="sm" variant="outline" onClick={() => void search.refetch()}>
                Try again
              </Button>
            </div>
          ) : null}
          <NotesGrid
            deviceNotes={deviceMatches}
            deviceLoaded={device.loaded}
            serverNotes={found}
            hasNextPage={!searchOffline && !search.isPlaceholderData && search.hasNextPage}
            loadingMore={search.isFetchingNextPage}
            onLoadMore={() => void search.fetchNextPage()}
            offlineNoData={false}
            listSettled={searchSettled && device.loaded}
            searchQuery={q}
            onOpen={open}
            onNew={openNew}
          />
        </div>
      ) : device.loaded && list.isError && listNotes.length === 0 && device.pending.length === 0 && online ? (
        <ErrorState
          message={describeCaptureError(list.error, "load your notes").message}
          onRetry={() => void list.refetch()}
        />
      ) : (
        <div className="flex-1">
          <NotesGrid
            deviceNotes={device.pending}
            deviceLoaded={device.loaded}
            serverNotes={listNotes}
            hasNextPage={list.hasNextPage}
            loadingMore={list.isFetchingNextPage}
            onLoadMore={() => void list.fetchNextPage()}
            offlineNoData={offlineNoData}
            listSettled={listSettled && device.loaded}
            onOpen={open}
            onNew={openNew}
          />
        </div>
      )}

      <div className="pointer-events-none sticky bottom-3 mt-4 flex justify-end">
        <Button
          type="button"
          size="lg"
          aria-label="New note"
          data-testid="new-note"
          className="pointer-events-auto size-14 rounded-full shadow-lg"
          onClick={openNew}
        >
          <Plus aria-hidden="true" className="size-6" />
        </Button>
      </div>
    </div>
  );
}
