// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The chat search results (LUM-1049), used by the Search page's Chats group and the chat list:
// one row per chat with the matching line, the matched words marked. Another member's shared
// chat is found by its shared summary only and says who shared it. Offline there is nothing to
// search (chats live on the server), so no request goes out.

import { MessageSquare, Users } from "lucide-react";
import { useEffect, useMemo } from "react";
import { Link } from "react-router-dom";

import { HighlightedText } from "@/components/HighlightedText";
import { Button, buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

import type { ApiClient } from "../../api/client";
import type { ConversationSearchHit } from "../../api/conversations";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import {
  chatHref,
  chatSearchError,
  errorCodeOf,
  hasTrigram,
  useChatSearch,
} from "./useChatSearch";

const HINT = "m-0 text-sm text-muted-foreground";
export const TRIGRAM_HINT = "Type a word of 3 or more letters or digits to search inside chats.";

function who(hit: ConversationSearchHit): string | null {
  if (hit.is_owner === false) return hit.shared_by ? `Shared by ${hit.shared_by}` : "Shared with your household";
  return null;
}

function ResultRow({
  hit,
  onOpen,
  active,
}: {
  hit: ConversationSearchHit;
  onOpen?: (hit: ConversationSearchHit) => void;
  active: boolean;
}): JSX.Element {
  const owner = hit.is_owner !== false;
  const { match } = hit;
  const by = who(hit);
  const rowClass =
    "h-auto min-h-9 w-full min-w-0 flex-col items-start justify-start whitespace-normal rounded-md px-2 py-1.5 text-left font-normal hover:bg-accent/40 pointer-coarse:min-h-[44px]";
  const inner = (
    <span className="flex w-full min-w-0 items-start gap-2">
      <span aria-hidden="true" data-kind={owner ? "own" : "household"} className="mt-0.5 shrink-0 text-muted-foreground">
        {owner ? <MessageSquare className="size-4" /> : <Users className="size-4" />}
      </span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="w-full break-words text-sm">
          {match.field === "title" ? <HighlightedText text={hit.title} spans={match.highlights} /> : hit.title}
          {owner && hit.share_status === "shared" ? <span className="text-xs text-muted-foreground"> · Shared</span> : null}
          {owner && hit.archived ? <span className="text-xs text-muted-foreground"> · Archived</span> : null}
        </span>
        <span className="w-full break-words text-xs text-muted-foreground">
          {by ? `${by} · ` : ""}
          {match.field === "title" ? null : <HighlightedText text={match.snippet} spans={match.highlights} />}
          {match.in_other_version ? <span className="ml-1 italic">In another version</span> : null}
        </span>
      </span>
    </span>
  );
  return (
    <li className="min-w-0">
      {onOpen ? (
        <Button
          type="button"
          variant="ghost"
          aria-current={active ? "true" : undefined}
          title={hit.title}
          className={rowClass}
          onClick={() => onOpen(hit)}
        >
          {inner}
        </Button>
      ) : (
        <Link
          to={chatHref(hit)}
          title={hit.title}
          className={cn(buttonVariants({ variant: "ghost" }), rowClass, "flex text-foreground no-underline")}
        >
          {inner}
        </Link>
      )}
    </li>
  );
}

export interface ChatSearchResultsProps {
  client: ApiClient;
  /** The words to search for (already trimmed to 2 or more characters). */
  term: string;
  pageSize: number;
  /** Opens a result in place. Leave out to draw each result as a link to its chat. */
  onOpen?: (hit: ConversationSearchHit) => void;
  /** The open chat, marked in the list. */
  activeId?: string | null;
  /** The Search page passes its own "Show all in chats" link; the list shows "Show more". */
  showAll?: JSX.Element | null;
  /** LUM-1040: search this project only; leave out for every project. */
  projectId?: string;
  onProjectGone?: () => void;
}

export function ChatSearchResults({
  client,
  term,
  pageSize,
  onOpen,
  activeId = null,
  showAll = null,
  projectId,
  onProjectGone,
}: ChatSearchResultsProps): JSX.Element {
  const online = useOnlineStatus();
  const search = useChatSearch(client, term, pageSize, online, projectId);
  const hits = useMemo(() => search.data?.pages.flatMap((p) => p.results) ?? [], [search.data]);
  const words = term.split(/\s+/u).filter((w) => w !== "");
  const showTrigramHint = words.length > 0 && !words.some(hasTrigram);
  const gone = errorCodeOf(search.error) === "project_not_found";
  useEffect(() => {
    if (gone) onProjectGone?.();
  }, [gone, onProjectGone]);

  if (!online) {
    return <p className={HINT} role="status">Chats can be searched when you&apos;re online.</p>;
  }
  const shown = hits;
  return (
    <div className="min-w-0 space-y-2" data-testid="chat-search-results">
      {search.isError ? (
        <div className="flex flex-wrap items-center gap-2" role="alert">
          <p className="m-0 text-sm">{chatSearchError(search.error)}</p>
          <Button type="button" size="sm" variant="outline" onClick={() => void search.refetch()}>
            Try again
          </Button>
        </div>
      ) : null}
      {search.isPending ? <p className={HINT} role="status">Searching chats…</p> : null}
      {!search.isPending && !search.isError && hits.length === 0 ? <p className={HINT}>No chats match.</p> : null}
      {shown.length > 0 ? (
        <ul className={cn("m-0 list-none space-y-1 p-0")} role="list" aria-label="Matching chats">
          {shown.map((hit) => (
            <ResultRow key={hit.conversation_id} hit={hit} onOpen={onOpen} active={hit.conversation_id === activeId} />
          ))}
        </ul>
      ) : null}
      {showAll !== null ? (shown.length > 0 ? showAll : null) : null}
      {showAll === null && search.hasNextPage ? (
        <Button type="button" size="sm" variant="outline" disabled={search.isFetchingNextPage} onClick={() => void search.fetchNextPage()}>
          Show more
        </Button>
      ) : null}
      {showTrigramHint ? <p className={HINT}>{TRIGRAM_HINT}</p> : null}
    </div>
  );
}
