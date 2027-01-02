// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The chat page's top bar (LUM-1047): round buttons on solid backgrounds, a title pill
// and one "Chat options" menu (Share, Export, Rename, Pin, Archive, Delete). It sits above the
// transcript, not inside the scroller, so it is not `sticky`.
//
// The title pill's accessible name is fixed ("Rename chat") and the title is its
// description, so a chat titled "Group chats" never matches a button named "Chats". It is
// plain text for a temporary, unsaved or shared (read-only) chat.
//
// Delete, rename, pin and archive go through `useChatRowActions`, the same hook as the sidebar. Errors
// from this bar's own actions are toasts (the chat has no inline error line here).

import { useQueryClient } from "@tanstack/react-query";
import { MoreHorizontal, SquarePen } from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { notifyError, notifyInfo } from "@/copy/feedback";
import { cn } from "@/lib/utils";

import type { ApiClient } from "../../api/client";
import type { ModelDescriptor } from "../../api/models";
import { EXPORT_FAILED_COPY, exportChatFile, type ExportMessage } from "./exportChat";
import { ShareChatDialog } from "./ShareConversation";
import { plainError, useChatRowActions } from "./useChatRowActions";
import { invalidateConversation } from "./useConversations";

const MAX_TITLE_LENGTH = 200;

export interface ChatTopBarProps {
  client: ApiClient;
  title: string;
  /** Undefined for a temporary or not yet saved chat. */
  conversationId?: string;
  temporary: boolean;
  /** Another member's shared chat: no actions at all. */
  readOnly: boolean;
  canShare: boolean;
  pinned: boolean;
  /** Off the chat list: "Bring back" instead of "Archive", and no Pin. */
  archived: boolean;
  /** What "Export" writes; absent or empty hides the Export items. */
  exportInput?: { messages: ExportMessage[]; catalog: readonly ModelDescriptor[] };
  /** The "Chats" sheet (trigger and content), built by the page. */
  chatsSheet: ReactNode;
  /**
   * LUM-1048: the chat list is in the shell's sidebar, so the Chats button and "Start a
   * new chat" are hidden (the list's own "New chat" pill is visible).
   */
  hideChatsButton: boolean;
  onNewChat(): void;
  onDeleted(conversationId: string): void;
}

const ROUND = "rounded-full border border-border bg-card shadow-sm";

export function ChatTopBar({
  client,
  title,
  conversationId,
  temporary,
  readOnly,
  canShare,
  pinned,
  archived,
  exportInput,
  chatsSheet,
  hideChatsButton,
  onNewChat,
  onDeleted,
}: ChatTopBarProps): JSX.Element {
  const qc = useQueryClient();
  const titleId = useId();
  const actions = useChatRowActions({ client, onDeleted });
  const { actionError, clearError, partialToast, clearPartialToast } = actions;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [shareOpen, setShareOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  // This bar has no inline error line: its own failures are toasts.
  useEffect(() => {
    if (actionError === null) return;
    notifyError(actionError);
    clearError();
  }, [actionError, clearError]);
  useEffect(() => {
    if (partialToast === null) return;
    notifyInfo("Deletion incomplete — some copies may remain.");
    clearPartialToast();
  }, [partialToast, clearPartialToast]);
  useEffect(() => {
    if (editing) inputRef.current?.focus();
  }, [editing]);

  const savedOwn = !temporary && !readOnly && conversationId !== undefined;
  const hasRows = (exportInput?.messages.length ?? 0) > 0;
  const showMenu = !readOnly && (savedOwn || hasRows);

  const startRename = (): void => {
    setDraft(title);
    setEditing(true);
  };
  const commitRename = (): void => {
    const next = draft.trim().slice(0, MAX_TITLE_LENGTH);
    setEditing(false);
    if (conversationId === undefined || next.length === 0 || next === title) return;
    actions.rename(conversationId, next);
  };

  const runExport = (ext: "md" | "txt"): void => {
    if (exportInput === undefined) return;
    try {
      exportChatFile({ title, messages: exportInput.messages, catalog: exportInput.catalog }, ext);
    } catch {
      notifyError(plainError(EXPORT_FAILED_COPY));
    }
  };

  return (
    <div className="flex shrink-0 items-center gap-2 pb-2">
      {hideChatsButton ? null : chatsSheet}
      <div className="flex min-w-0 flex-1 justify-center">
        {editing ? (
          <input
            ref={inputRef}
            aria-label="Chat title"
            value={draft}
            maxLength={MAX_TITLE_LENGTH}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={commitRename}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                commitRename();
              } else if (e.key === "Escape") {
                e.preventDefault();
                setEditing(false);
              }
            }}
            className={cn(ROUND, "h-8 w-full max-w-sm px-3 text-sm outline-none focus-visible:ring-3 focus-visible:ring-ring")}
          />
        ) : savedOwn ? (
          <Button
            type="button"
            variant="ghost"
            aria-label="Rename chat"
            aria-describedby={titleId}
            onClick={startRename}
            className={cn(ROUND, "h-8 max-w-[50%] min-w-0 px-3 text-sm font-medium pointer-coarse:h-[44px]")}
          >
            <span id={titleId} className="block truncate">
              {title}
            </span>
          </Button>
        ) : (
          <span className={cn(ROUND, "inline-flex h-8 max-w-[50%] min-w-0 items-center truncate px-3 text-sm font-medium")}>
            <span className="truncate">{title}</span>
          </span>
        )}
      </div>
      {hideChatsButton ? null : (
        <Button
          variant="ghost"
          size="icon-sm"
          className={ROUND}
          aria-label="Start a new chat"
          onClick={onNewChat}
        >
          <SquarePen aria-hidden="true" />
        </Button>
      )}
      {showMenu ? (
        <DropdownMenu>
          <DropdownMenuTrigger
            render={<Button type="button" variant="ghost" size="icon-sm" className={ROUND} aria-label="Chat options" />}
          >
            <MoreHorizontal aria-hidden="true" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-auto min-w-48">
            {savedOwn && canShare ? (
              <DropdownMenuItem onClick={() => setShareOpen(true)}>Share with household</DropdownMenuItem>
            ) : null}
            {hasRows ? (
              <DropdownMenuGroup>
                <DropdownMenuLabel>Export</DropdownMenuLabel>
                <DropdownMenuItem onClick={() => runExport("md")}>Markdown (.md)</DropdownMenuItem>
                <DropdownMenuItem onClick={() => runExport("txt")}>Plain text (.txt)</DropdownMenuItem>
              </DropdownMenuGroup>
            ) : null}
            {savedOwn ? (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem onClick={startRename}>Rename</DropdownMenuItem>
                {/* A chat with no saved messages (summary only): Core refuses both. */}
                {hasRows && !archived ? (
                  <DropdownMenuItem onClick={() => actions.togglePin(conversationId, !pinned)}>
                    {pinned ? "Unpin" : "Pin"}
                  </DropdownMenuItem>
                ) : null}
                {hasRows || archived ? (
                  <DropdownMenuItem onClick={() => actions.toggleArchive(conversationId, !archived)}>
                    {archived ? "Bring back" : "Archive"}
                  </DropdownMenuItem>
                ) : null}
                <DropdownMenuItem variant="destructive" onClick={() => void actions.remove(conversationId)}>
                  Delete chat
                </DropdownMenuItem>
              </>
            ) : null}
          </DropdownMenuContent>
        </DropdownMenu>
      ) : null}
      {actions.dialog}
      {savedOwn && canShare ? (
        <ShareChatDialog
          open={shareOpen}
          onOpenChange={setShareOpen}
          client={client}
          conversationId={conversationId}
          onChanged={() => void invalidateConversation(qc, conversationId)}
        />
      ) : null}
    </div>
  );
}
