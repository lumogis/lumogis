// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the Search page shows before anything is typed: the newest few of each kind. Each group asks
// only when it is shown. Email has no recent rows.

import { useQuery } from "@tanstack/react-query";
import { BookOpen, MessageSquare, StickyNote } from "lucide-react";

import { useAuth } from "../../auth/AuthProvider";
import { listCaptures } from "../../api/captures";
import { listConversations } from "../../api/conversations";
import { listDocuments } from "../../api/documents";
import { listEntities } from "../../api/search";
import { Row, RowList } from "../../components/page/RowList";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { humanizeStoredName } from "../../util/humanizeStoredName";
import { buildGridNotes, noteLabel } from "../capture/noteSummary";
import { useDeviceNotes } from "../capture/useDeviceNotes";
import { NOTES_RECENT_KEY } from "../capture/useNotesList";
import { conversationsQueryKey } from "../chat/useConversations";
import { ORIGIN_ICONS, originOf } from "../documents/documentOrigin";
import { rowFacts } from "../documents/documentRow";
import { documentsQueryKey } from "../documents/useDocuments";
import { ProjectsSearchGroup } from "./ProjectsSearchGroup";
import { GroupError, HINT, SearchGroup } from "./SearchGroup";
import type { SearchKind } from "./searchFilters";

export const RECENT_SHOWN = 5;

interface RecentState {
  isPending: boolean;
  isError: boolean;
  refetch: () => unknown;
}

function RecentGroup({
  title,
  label,
  noun,
  state,
  count,
  children,
}: {
  title: string;
  label: string;
  noun: string;
  state: RecentState;
  count: number;
  children: JSX.Element[];
}): JSX.Element {
  const online = useOnlineStatus();
  return (
    <SearchGroup title={title} label={label}>
      {!online && count === 0 && (state.isPending || state.isError) ? (
        <p className={HINT} role="status">Your {noun} can be shown when you&apos;re online.</p>
      ) : state.isError && count === 0 ? (
        <GroupError message={`Your ${noun} couldn't be loaded right now.`} onRetry={() => void state.refetch()} />
      ) : state.isPending && count === 0 ? (
        <p className={HINT} role="status">Loading {noun}…</p>
      ) : count === 0 ? (
        <p className={HINT}>No {noun} yet.</p>
      ) : (
        <RowList aria-label={`Recent ${noun}`}>{children}</RowList>
      )}
    </SearchGroup>
  );
}

function RecentDocuments(): JSX.Element {
  const { client } = useAuth();
  const list = useQuery({
    queryKey: [...documentsQueryKey, "recent"],
    queryFn: ({ signal }) => listDocuments(client, signal, { limit: RECENT_SHOWN }),
  });
  // A file still being read has no page yet.
  const docs = (list.data?.documents ?? []).filter((d) => d.document_id !== null).slice(0, RECENT_SHOWN);
  return (
    <RecentGroup title="Documents" label="Document results" noun="documents" state={list} count={docs.length}>
      {docs.map((doc) => (
        <Row
          key={doc.document_id}
          to={`/documents/${doc.document_id}`}
          icon={ORIGIN_ICONS[originOf(doc.file_path)]}
          title={humanizeStoredName(doc.display_name, doc.file_path)}
          description={rowFacts(doc).who}
        />
      ))}
    </RecentGroup>
  );
}

function RecentChats(): JSX.Element {
  const { client } = useAuth();
  const list = useQuery({
    queryKey: [...conversationsQueryKey, "recent"],
    queryFn: ({ signal }) => listConversations(client, { section: "mine", limit: RECENT_SHOWN }, signal),
  });
  // Pinned chats come apart from the rest; here only the date counts.
  const chats = [...(list.data?.pinned ?? []), ...(list.data?.conversations ?? [])]
    .sort((a, b) => b.ended_at.localeCompare(a.ended_at))
    .slice(0, RECENT_SHOWN);
  return (
    <RecentGroup title="Chats" label="Chat results" noun="chats" state={list} count={chats.length}>
      {chats.map((chat) => (
        <Row
          key={chat.conversation_id}
          to={`/chat/${encodeURIComponent(chat.conversation_id)}`}
          icon={MessageSquare}
          title={chat.title}
        />
      ))}
    </RecentGroup>
  );
}

function RecentNotes(): JSX.Element {
  const { client, user } = useAuth();
  const device = useDeviceNotes(user?.id ?? "");
  const list = useQuery({
    queryKey: NOTES_RECENT_KEY,
    queryFn: () => listCaptures(client, { limit: RECENT_SHOWN }),
  });
  // Nothing is drawn until this device's notes are read: an unsent edit never shows the server's words.
  const grid = device.loaded ? buildGridNotes(device.pending, list.data?.captures ?? []) : { pinned: [], others: [] };
  const notes = [...grid.pinned, ...grid.others].slice(0, RECENT_SHOWN);
  const state = { isPending: list.isPending || !device.loaded, isError: list.isError, refetch: list.refetch };
  return (
    <RecentGroup title="Notes" label="Note results" noun="notes" state={state} count={notes.length}>
      {notes.map((note) => (
        <Row key={note.key} to={note.href} icon={StickyNote} title={noteLabel(note)} />
      ))}
    </RecentGroup>
  );
}

function RecentEntries(): JSX.Element {
  const { client } = useAuth();
  const list = useQuery({
    queryKey: ["kg", "recent"],
    queryFn: ({ signal }) => listEntities(client, { sort: "recent", limit: RECENT_SHOWN }, signal),
  });
  const entries = list.data?.entities ?? [];
  return (
    <RecentGroup title="Entries" label="Entry results" noun="entries" state={list} count={entries.length}>
      {entries.map((entry) => (
        <Row
          key={entry.entity_id}
          to={`/entities/${encodeURIComponent(entry.entity_id)}`}
          icon={BookOpen}
          title={entry.name}
          description={entry.type ?? undefined}
        />
      ))}
    </RecentGroup>
  );
}

export function RecentItems({ shows }: { shows: (kind: SearchKind) => boolean }): JSX.Element {
  return (
    <>
      <p className={HINT}>Your latest items. Type to search.</p>
      {shows("documents") ? <RecentDocuments /> : null}
      {shows("chats") ? <RecentChats /> : null}
      {shows("notes") ? <RecentNotes /> : null}
      {shows("projects") ? <ProjectsSearchGroup query="" limit={RECENT_SHOWN} /> : null}
      {shows("entries") ? <RecentEntries /> : null}
    </>
  );
}
