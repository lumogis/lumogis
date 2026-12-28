// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Chats group on the Search page (LUM-1049): the words of the member's own chats (titles,
// questions and answers) and other members' shared chats by their shared summary. Shown apart
// from documents and notes, never ranked with them. The top few matches open their chat at the
// matching message; Show all in chats opens the chat list's search on the same words.

import { useAuth } from "../../auth/AuthProvider";
import { ChatSearchResults } from "../chat/ChatSearchResults";
import { searchTerm } from "../capture/useNotesSearch";
import { HINT, SearchGroup, ShowAllButton, ShowAllLink } from "./SearchGroup";

/** How many matching chats the Search page shows; the rest are a tap away in Chat. */
export const SEARCH_CHATS_SHOWN = 5;

export interface ChatsSearchGroupProps {
  /** The Search page's debounced words. */
  query: string;
  pageSize?: number;
  projectId?: string;
  /** The Chats view: more results load here ("Show more"). */
  paged?: boolean;
  /** Narrows the page to chats, in place of the link to the chat list. */
  onShowAll?: () => void;
  onProjectGone?: () => void;
}

export function ChatsSearchGroup({
  query,
  pageSize = SEARCH_CHATS_SHOWN,
  projectId,
  paged = false,
  onShowAll,
  onProjectGone,
}: ChatsSearchGroupProps): JSX.Element {
  const { client } = useAuth();
  const term = searchTerm(query);
  const showAll = onShowAll ? (
    <ShowAllButton onClick={onShowAll}>Show all chats</ShowAllButton>
  ) : projectId ? null : (
    <ShowAllLink to={`/chat?${new URLSearchParams({ search: term }).toString()}`}>Show all in chats</ShowAllLink>
  );
  return (
    <SearchGroup title="Chats" label="Chat results">
      {term ? (
        <ChatSearchResults
          client={client}
          term={term}
          pageSize={pageSize}
          projectId={projectId}
          onProjectGone={onProjectGone}
          showAll={paged ? null : showAll}
        />
      ) : query.trim() ? (
        <p className={HINT}>Type at least 2 letters to search chats.</p>
      ) : (
        <p className={HINT}>Type to search your chats.</p>
      )}
    </SearchGroup>
  );
}
