// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
//
// The chat list (LUM-162, rebuilt on saved chats in LUM-994).
//
// One "Chats" list, newest first as Core sends it, grouped by `ended_at` (the
// chat's last activity). A chat is listed from its first message; its summary
// line appears only once Core has made one. The open chat is marked from the URL
// (`activeId`). Rename is inline (Enter saves, Esc cancels) with an optimistic
// update that rolls back with an error line when Core refuses it.

import { Pencil, Pin, PinOff, Share2, Trash2 } from "lucide-react";
import { useCallback, useId, useMemo, useState } from "react";

import { ErrorAlert } from "@/components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { Button } from "@/components/ui/button";
import { describeError } from "@/copy/errors";
import { cn } from "@/lib/utils";

import { type ApiClient } from "../../api/client";
import { type ConversationSummary } from "../../api/conversations";
import {
  CONVERSATION_GROUP_LABELS,
  CONVERSATION_GROUP_ORDER,
  groupConversationByEndedAt,
  type ConversationGroup,
} from "./conversationGroups";
import { ShareConversation } from "./ShareConversation";
import { TOO_MANY_PINNED_COPY, useChatRowActions } from "./useChatRowActions";
import { flattenConversations, useConversationList } from "./useConversations";

/** Longest title Core accepts (`PUT /conversations/{id}`, 422 `invalid_title` above it). */
const MAX_TITLE_LENGTH = 200;

// Re-exported: the pin message now lives with the actions hook (LUM-1047).
export { TOO_MANY_PINNED_COPY };

export interface ConversationSidebarProps {
  client: ApiClient;
  /** The chat open in the page (from the URL), marked in the list. */
  activeId?: string | null;
  /** A row was chosen. */
  onOpen(conversationId: string): void;
  /** A chat was deleted; the page closes it when it was the open one. */
  onDeleted?(conversationId: string): void;
}

export function ConversationSidebar({
  client,
  activeId = null,
  onOpen,
  onDeleted,
}: ConversationSidebarProps): JSX.Element {
  const list = useConversationList(client);
  const items = useMemo(() => flattenConversations(list.data), [list.data]);
  const {
    rename,
    togglePin,
    remove,
    dialog,
    pinPending,
    actionError,
    clearError,
    partialToast,
    clearPartialToast,
  } = useChatRowActions({ client, onDeleted });
  const [shareOpenId, setShareOpenId] = useState<string | null>(null); // LUM-582
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");

  const pinned = useMemo(() => list.data?.pages[0]?.pinned ?? [], [list.data]);

  const startRename = useCallback((c: ConversationSummary) => {
    clearError();
    setRenamingId(c.conversation_id);
    setRenameDraft(c.title);
  }, [clearError]);

  const commitRename = useCallback(
    (c: ConversationSummary) => {
      const title = renameDraft.trim();
      setRenamingId(null);
      if (title.length === 0 || title === c.title) return;
      rename(c.conversation_id, title);
    },
    [renameDraft, rename],
  );

  const grouped = useMemo(() => {
    const buckets: Record<ConversationGroup, ConversationSummary[]> = {
      today: [],
      yesterday: [],
      last7: [],
      older: [],
    };
    for (const c of items) {
      buckets[groupConversationByEndedAt(c.ended_at)].push(c);
    }
    return buckets;
  }, [items]);

  const headingId = useId();
  const loading = list.isPending;
  const loadError = useMemo(
    () => (list.isError ? describeError(list.error, { action: "load your chats" }) : null),
    [list.isError, list.error],
  );
  const error = loadError ?? actionError;
  // LUM-993: same data and actions, new look — one line per chat with its
  // summary under it. Rename, Share and Delete sit over the row's right end and show on
  // hover or keyboard focus (always on touch, and while Share is open): they
  // take no width, so titles use it all, and they stay in the accessibility tree.
  const action =
    "inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground outline-none hover:bg-background hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 pointer-coarse:size-[44px]";
  const renderRow = (c: ConversationSummary) => {
                  const active = c.conversation_id === activeId;
                  const owner = c.is_owner !== false;
                  return (
                    <li key={c.conversation_id} className="group flex flex-col" data-conversation-id={c.conversation_id}>
                      <div
                        className={cn(
                          "relative flex items-center gap-0.5 rounded-md pointer-coarse:pr-1",
                          active ? "bg-accent-soft text-accent-text" : "hover:bg-muted",
                        )}
                      >
                        {renamingId === c.conversation_id ? (
                          <input
                            // Opens on a deliberate Rename click, so focus goes to the field.
                            autoFocus
                            aria-label="Chat title"
                            value={renameDraft}
                            maxLength={MAX_TITLE_LENGTH}
                            className="m-1 min-h-9 min-w-0 flex-1 rounded-md border border-input bg-background px-2 text-sm outline-none focus-visible:ring-3 focus-visible:ring-ring/50 pointer-coarse:min-h-[44px]"
                            onChange={(e) => setRenameDraft(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") {
                                e.preventDefault();
                                commitRename(c);
                              } else if (e.key === "Escape") {
                                e.preventDefault();
                                setRenamingId(null);
                              }
                            }}
                            onBlur={() => setRenamingId((cur) => (cur === c.conversation_id ? null : cur))}
                          />
                        ) : (
                          <Button
                            type="button"
                            variant="ghost"
                            aria-current={active ? "true" : undefined}
                            className="h-auto justify-start whitespace-normal font-normal hover:bg-transparent flex min-h-9 min-w-0 flex-1 flex-col items-start rounded-md px-2 py-1.5 text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50 pointer-coarse:min-h-[44px]"
                            onClick={() => onOpen(c.conversation_id)}
                          >
                            <span className="w-full truncate text-sm">
                              {c.title}
                              {c.share_status === "shared" ? (
                                <span
                                  className="text-xs text-muted-foreground"
                                  data-testid={`conversation-list-shared-badge-${c.conversation_id}`}
                                >
                                  {" "}
                                  · Shared
                                </span>
                              ) : null}
                            </span>
                            {c.summary.trim().length > 0 ? (
                              <span className="w-full truncate text-xs text-muted-foreground">{c.summary}</span>
                            ) : null}
                          </Button>
                        )}
                        {renamingId === c.conversation_id ? null : (
                          <div
                            className={cn(
                              "absolute top-1/2 right-1 flex -translate-y-1/2 gap-0.5 rounded-md bg-muted opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 pointer-coarse:static pointer-coarse:translate-y-0 pointer-coarse:bg-transparent pointer-coarse:opacity-100",
                              shareOpenId === c.conversation_id && "opacity-100",
                            )}
                          >
                            {/* Only the owner can rename, share or delete: the server answers 404 to anyone
                                else, and a household-shared row is a read-only projection. */}
                            {owner ? (
                              <Button
                                type="button"
                                variant="ghost"
                                className={action}
                                aria-label={`Rename ${c.title}`}
                                onClick={() => startRename(c)}
                              >
                                <Pencil className="size-3.5" aria-hidden="true" />
                              </Button>
                            ) : null}
                            {owner && c.scope === "personal" && (c.message_count ?? 0) > 0 ? (
                              <Button
                                type="button"
                                variant="ghost"
                                className={action}
                                aria-label={c.pinned === true ? `Unpin ${c.title}` : `Pin ${c.title}`}
                                aria-pressed={c.pinned === true}
                                disabled={pinPending}
                                onClick={() => {
                                  togglePin(c.conversation_id, c.pinned !== true);
                                }}
                              >
                                {c.pinned === true ? (
                                  <PinOff className="size-3.5" aria-hidden="true" />
                                ) : (
                                  <Pin className="size-3.5" aria-hidden="true" />
                                )}
                              </Button>
                            ) : null}
                            {owner ? (
                              <Button
                                type="button"
                                variant="ghost"
                                className={action}
                                aria-label={`Share ${c.title}`}
                                aria-expanded={shareOpenId === c.conversation_id}
                                data-testid={`share-conversation-${c.conversation_id}`}
                                onClick={() => setShareOpenId((cur) => (cur === c.conversation_id ? null : c.conversation_id))}
                              >
                                <Share2 className="size-3.5" aria-hidden="true" />
                              </Button>
                            ) : null}
                            {owner ? (
                              <Button
                                type="button"
                                variant="ghost"
                                className={cn(action, "hover:text-destructive")}
                                aria-label={`Delete ${c.title}`}
                                onClick={() => void remove(c.conversation_id)}
                              >
                                <Trash2 className="size-3.5" aria-hidden="true" />
                              </Button>
                            ) : null}
                          </div>
                        )}
                      </div>
                      {shareOpenId === c.conversation_id ? (
                        <div className="px-2 pt-1 pb-2">
                          <ShareConversation client={client} conversationId={c.conversation_id} />
                        </div>
                      ) : null}
                    </li>
                  );
  };

  return (
    <section className="flex flex-col gap-1" data-testid="conversation-sidebar" aria-labelledby={headingId}>
      <h2 id={headingId} className="m-0 px-2 text-xs font-medium text-muted-foreground">
        Chats
      </h2>
      {loading && (
        <LoadingPlaceholder className="px-2">
          <SkeletonText lines={2} />
        </LoadingPlaceholder>
      )}
      <ErrorAlert error={error} className="text-xs" />
      {!loading && !list.isError && items.length === 0 && pinned.length === 0 && (
        <p className="m-0 px-2 text-xs text-muted-foreground">Chats you start show up here.</p>
      )}
      {partialToast !== null && (
        <p role="status" className="m-0 px-2 text-xs text-destructive">
          <Button
            type="button"
            variant="link"
            size="xs"
            className="h-auto p-0 text-xs text-destructive underline"
            onClick={clearPartialToast}
          >
            {partialToast}
          </Button>
        </p>
      )}
      <ul className="m-0 flex list-none flex-col gap-2 p-0" role="list">
        {pinned.length > 0 ? (
          <li className="flex flex-col gap-0.5" data-testid="pinned-chats">
            <span className="px-2 pt-1 text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
              Pinned
            </span>
            <ul className="m-0 flex list-none flex-col gap-0.5 p-0" role="list">
              {pinned.map((c) => renderRow(c))}
            </ul>
          </li>
        ) : null}
        {CONVERSATION_GROUP_ORDER.map((group) => {
          const rows = grouped[group];
          if (rows.length === 0) return null;
          return (
            <li key={group} className="flex flex-col gap-0.5">
              <span className="px-2 pt-1 text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
                {CONVERSATION_GROUP_LABELS[group]}
              </span>
              <ul className="m-0 flex list-none flex-col gap-0.5 p-0" role="list">
                {rows.map((c) => renderRow(c))}
              </ul>
            </li>
          );
        })}
      </ul>
      {list.hasNextPage ? (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="justify-start text-xs text-muted-foreground"
          disabled={list.isFetchingNextPage}
          onClick={() => void list.fetchNextPage()}
        >
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      ) : null}
      {dialog}
    </section>
  );
}
