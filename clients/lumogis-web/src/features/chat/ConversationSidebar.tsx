// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The chat list (LUM-162, rebuilt on saved chats in LUM-994).
//
// One "Chats" list, newest first as Core sends it, grouped by `ended_at` (the
// chat's last activity). A chat is listed from its first message; its summary
// line appears only once Core has made one. The open chat is marked from the URL
// (`activeId`). Rename is inline (Enter saves, Esc cancels) with an optimistic
// update that rolls back with an error line when Core refuses it.
//
// LUM-1048: two sections read from two lists (`section=mine|household`): your own chats
// (Pinned, then the date groups) and "Shared with the household" (other members' shared
// chats, newest first, each saying who shared it). A row never repeats its title as its
// subtitle. `ChatListPanel` wraps the list for the desktop sidebar and the phone drawer.
//
// LUM-1048 follow-up: on a touch screen (coarse pointer) a row has ONE "⋯" button, "Chat
// options for {title}", instead of Rename, Pin, Share and Delete side by side (four 44 px
// buttons cut own titles to "Roo…"). It opens a bottom sheet with the top bar's row actions
// through the same `useChatRowActions`; Export stays in the top bar (it needs the loaded
// transcript). With a mouse the row keeps its hover-revealed buttons. Which one shows is
// CSS (`pointer-coarse:`), so the other is `display: none` and out of the accessibility tree.

import {
  Archive,
  ArchiveRestore,
  ArrowLeft,
  EyeOff,
  MessageSquare,
  MoreHorizontal,
  Pencil,
  Pin,
  PinOff,
  Plus,
  Search,
  Share2,
  Trash2,
  FolderInput,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type DragEvent,
  type KeyboardEvent,
  type MouseEvent,
} from "react";

import { ErrorAlert } from "@/components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Sheet, SheetAction, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { initialsFor } from "@/components/shell/initials";
import { describeError } from "@/copy/errors";
import { cn } from "@/lib/utils";

import { type ApiClient } from "../../api/client";
import { type ConversationSearchHit, type ConversationSummary } from "../../api/conversations";
import { useDebounced } from "../../hooks/useDebounced";
import { searchTerm } from "../capture/useNotesSearch";
import { ChatSearchResults } from "./ChatSearchResults";
import {
  CONVERSATION_GROUP_LABELS,
  CONVERSATION_GROUP_ORDER,
  groupConversationByEndedAt,
  type ConversationGroup,
} from "./conversationGroups";
import { MOVE_TO_PROJECT } from "../projects/copy";
import { MoveToProjectDialog } from "../projects/MoveToProjectDialog";
import { ProjectsSection } from "../projects/ProjectsSection";
import { useProjects } from "../projects/useProjects";
import { ShareChatDialog, ShareConversation } from "./ShareConversation";
import { TOO_MANY_PINNED_COPY, useChatRowActions } from "./useChatRowActions";
import { flattenConversations, useArchivedConversationList, useConversationList } from "./useConversations";

/** Longest title Core accepts (`PUT /conversations/{id}`, 422 `invalid_title` above it). */
const MAX_TITLE_LENGTH = 200;

// Re-exported: the pin message now lives with the actions hook (LUM-1047).
export { TOO_MANY_PINNED_COPY };

/** A row in the phone "Chat options" sheet: the Add sheet's row style (LUM-1048). */
const SHEET_ROW =
  "h-auto min-h-[44px] w-full justify-start gap-3 rounded-lg px-3 text-base font-normal [&_svg]:size-5";

/** Lowercase, collapsed whitespace, trailing `.…!?` removed: for the "no repeated title" rule. */
function normalise(text: string): string {
  return text
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim()
    .replace(/[.…!?]+$/u, "")
    .trim();
}

/**
 * The row's second line (LUM-1048, item 7). Another member's shared row says who shared it
 * ("Shared by Anna", or "Shared with your household" when the name is unknown), then the
 * summary. Any row's summary is left out when it is empty or starts with the title.
 */
// eslint-disable-next-line react-refresh/only-export-components -- the row rule travels with the list (and its tests)
export function subtitleFor(c: ConversationSummary): string | null {
  const summary = c.summary.trim();
  const s = normalise(summary);
  const t = normalise(c.title);
  // Repeats the title: equal, or the title followed by a word boundary ("Plan" does not
  // swallow "Planning the garden").
  const repeats = s === t || (s.startsWith(t) && /^[\s:,.;…!?–—-]/u.test(s.slice(t.length)));
  const showSummary = summary.length > 0 && !repeats;
  if (c.is_owner === false) {
    const who = c.shared_by ? `Shared by ${c.shared_by}` : "Shared with your household";
    return showSummary ? `${who} · ${summary}` : who;
  }
  return showSummary ? summary : null;
}

export interface ConversationSidebarProps {
  client: ApiClient;
  /** The chat open in the page (from the URL), marked in the list. */
  activeId?: string | null;
  /** A row was chosen. */
  onOpen(conversationId: string): void;
  /** A chat was deleted; the page closes it when it was the open one. */
  onDeleted?(conversationId: string): void;
  /** The "Chats" heading is visually hidden (the drawer's sheet title already says it). */
  hideHeading?: boolean;
  /** A search result was chosen (LUM-1049): open that chat, at the matching message. */
  onOpenResult?(hit: ConversationSearchHit): void;
}

export function ConversationSidebar({
  client,
  activeId = null,
  onOpen,
  onDeleted,
  hideHeading = false,
}: ConversationSidebarProps): JSX.Element {
  const list = useConversationList(client, "mine");
  const household = useConversationList(client, "household");
  // The archived view replaces the list in place; its chats are read only while it is open.
  const [showArchived, setShowArchived] = useState(false);
  const archivedList = useArchivedConversationList(client, showArchived);
  const archivedItems = useMemo(() => flattenConversations(archivedList.data), [archivedList.data]);
  const hasArchived = list.data?.pages[0]?.has_archived === true;
  // Where focus goes after switching: the button that switched is gone by then.
  const focusAfterSwitch = useRef(false);
  const backButton = useRef<HTMLButtonElement | null>(null);
  const archivedRow = useRef<HTMLButtonElement | null>(null);
  const heading = useRef<HTMLHeadingElement | null>(null);
  useEffect(() => {
    if (!focusAfterSwitch.current) return;
    focusAfterSwitch.current = false;
    if (showArchived) backButton.current?.focus();
    else (archivedRow.current ?? heading.current)?.focus();
  }, [showArchived]);
  const switchView = (archived: boolean) => {
    focusAfterSwitch.current = true;
    clearError();
    setShowArchived(archived);
  };
  // LUM-1040: the project each of your own chats is filed in shows as a small label; a project
  // the list does not hold (still loading, failed, no longer visible) shows no label at all.
  const projects = useProjects(client);
  const projectNames = useMemo(
    () => new Map((projects.data ?? []).map((p) => [p.project_id, p.name] as const)),
    [projects.data],
  );
  const [moveFor, setMoveFor] = useState<ConversationSummary | null>(null);
  const items = useMemo(() => flattenConversations(list.data), [list.data]);
  const householdItems = useMemo(() => flattenConversations(household.data), [household.data]);
  const {
    rename,
    togglePin,
    toggleArchive,
    remove,
    dialog,
    pinPending,
    archivePending,
    actionError,
    clearError,
    partialToast,
    clearPartialToast,
  } = useChatRowActions({ client, onDeleted });
  const [shareOpenId, setShareOpenId] = useState<string | null>(null); // LUM-582
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  // The phone "Chat options" sheet (one for the list) and the Share layer it opens.
  const [optionsFor, setOptionsFor] = useState<ConversationSummary | null>(null);
  const [shareDialogId, setShareDialogId] = useState<string | null>(null);
  // Share and Delete wait until the sheet has closed: their layers must not open under a
  // closing modal sheet. Rename opens the title box at once, without `autoFocus`, and the
  // sheet hands focus to it as it closes (`finalFocus`): focused any other way, the box lost
  // focus to the drawer's "Chats" button, and a blur ends the rename (Playwright, 390 touch).
  const afterClose = useRef<(() => void) | null>(null);
  const renameFromSheet = useRef(false);
  // LUM-1095: Rename picked in a row's "⋯" menu. That menu unmounts with its trigger, and
  // base-ui would then focus an earlier popup's trigger, blurring (and so ending) the rename.
  const renameFromMenu = useRef(false);
  const renameInput = useRef<HTMLInputElement | null>(null);

  const pinned = useMemo(() => list.data?.pages[0]?.pinned ?? [], [list.data]);

  const startRename = useCallback((c: ConversationSummary, fromSheet = false) => {
    renameFromSheet.current = fromSheet;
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
  const householdHeadingId = useId();
  const householdError = useMemo(
    () =>
      household.isError ? describeError(household.error, { action: "load the household's chats" }) : null,
    [household.isError, household.error],
  );
  const loading = list.isPending;
  const loadError = useMemo(
    () => (list.isError ? describeError(list.error, { action: "load your chats" }) : null),
    [list.isError, list.error],
  );
  const archivedError = useMemo(
    () =>
      archivedList.isError ? describeError(archivedList.error, { action: "load your archived chats" }) : null,
    [archivedList.isError, archivedList.error],
  );
  const error = (showArchived ? archivedError : loadError) ?? actionError;
  // LUM-993: same data and actions, new look — one line per chat with its
  // summary under it. With a mouse, Rename, Pin, Share and Delete sit over the row's right
  // end and show on hover or keyboard focus (and while Share is open): they take no width,
  // so titles use it all, and they stay in the accessibility tree. On a touch screen they
  // are hidden and the row's one "⋯" button opens the "Chat options" sheet instead.
  const action =
    "inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground outline-none hover:bg-background hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring";
  const closeOptions = (then?: () => void) => {
    afterClose.current = then ?? null;
    setOptionsFor(null);
  };
  const optionRows = (c: ConversationSummary): Array<{
    key: string;
    label: string;
    icon: LucideIcon;
    destructive?: boolean;
    disabled?: boolean;
    onSelect(): void;
  }> => [
    {
      key: "share",
      label: "Share with household",
      icon: Share2,
      onSelect: () => closeOptions(() => setShareDialogId(c.conversation_id)),
    },
    ...(c.scope === "personal" && (c.message_count ?? 0) > 0
      ? [
          {
            key: "move",
            label: MOVE_TO_PROJECT,
            icon: FolderInput,
            onSelect: () => closeOptions(() => setMoveFor(c)),
          },
        ]
      : []),
    {
      key: "rename",
      label: "Rename",
      icon: Pencil,
      onSelect: () => {
        startRename(c, true);
        closeOptions();
      },
    },
    // No Pin on an archived chat: Bring back comes first.
    ...(c.scope === "personal" && (c.message_count ?? 0) > 0 && c.archived !== true
      ? [
          {
            key: "pin",
            label: c.pinned === true ? "Unpin" : "Pin",
            icon: c.pinned === true ? PinOff : Pin,
            disabled: pinPending,
            onSelect: () => {
              togglePin(c.conversation_id, c.pinned !== true);
              closeOptions();
            },
          },
        ]
      : []),
    ...(c.scope === "personal" && (c.message_count ?? 0) > 0
      ? [
          {
            key: "archive",
            label: c.archived === true ? "Bring back" : "Archive",
            icon: c.archived === true ? ArchiveRestore : Archive,
            disabled: archivePending,
            onSelect: () => {
              toggleArchive(c.conversation_id, c.archived !== true);
              closeOptions();
            },
          },
        ]
      : []),
    {
      key: "delete",
      label: "Delete chat",
      icon: Trash2,
      destructive: true,
      onSelect: () => closeOptions(() => void remove(c.conversation_id)),
    },
  ];
  // The mouse menu (LUM-1095): the sheet's rows, but Share opens under the row as before, and
  // Rename opens the title box at once with `autoFocus`: the box replaces the "⋯", so the
  // menu unmounts with it and never hands focus back.
  const menuRows = (c: ConversationSummary) =>
    optionRows(c).map((r) => {
      if (r.key === "share") {
        return {
          ...r,
          onSelect: () => setShareOpenId((cur) => (cur === c.conversation_id ? null : c.conversation_id)),
        };
      }
      if (r.key === "rename") {
        return {
          ...r,
          onSelect: () => {
            renameFromMenu.current = true;
            startRename(c);
          },
        };
      }
      if (r.key === "pin") return { ...r, onSelect: () => togglePin(c.conversation_id, c.pinned !== true) };
      if (r.key === "archive") {
        return { ...r, onSelect: () => toggleArchive(c.conversation_id, c.archived !== true) };
      }
      if (r.key === "move") return { ...r, onSelect: () => setMoveFor(c) };
      if (r.key === "delete") return { ...r, onSelect: () => void remove(c.conversation_id) };
      return r;
    });
  const renderRow = (c: ConversationSummary) => {
                  const active = c.conversation_id === activeId;
                  const owner = c.is_owner !== false;
                  const subtitle = subtitleFor(c);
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
                            // Opens on a deliberate Rename click, so focus goes to the field (from the
                            // phone sheet, the sheet's `finalFocus` moves it there instead).
                            ref={renameInput}
                            autoFocus={!renameFromSheet.current}
                            aria-label="Chat title"
                            value={renameDraft}
                            maxLength={MAX_TITLE_LENGTH}
                            className="m-1 min-h-9 min-w-0 flex-1 rounded-md border border-input bg-background px-2 text-sm outline-none focus-visible:ring-3 focus-visible:ring-ring pointer-coarse:min-h-[44px]"
                            onChange={(e) => setRenameDraft(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") {
                                e.preventDefault();
                                commitRename(c);
                              } else if (e.key === "Escape") {
                                // Escape cancels the rename only: in the phone drawer it must not
                                // also reach the drawer, which closes on Escape.
                                e.preventDefault();
                                e.stopPropagation();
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
                            title={c.title}
                            className="h-auto justify-start whitespace-normal font-normal hover:bg-transparent flex min-h-9 min-w-0 flex-1 flex-col items-start rounded-md px-2 py-1.5 text-left outline-none focus-visible:ring-3 focus-visible:ring-ring pointer-coarse:min-h-[44px]"
                            onClick={() => onOpen(c.conversation_id)}
                          >
                            <span className="flex w-full min-w-0 items-start gap-2">
                              <span
                                aria-hidden="true"
                                data-kind={owner ? "own" : "household"}
                                className="mt-0.5 shrink-0 text-muted-foreground"
                              >
                                {owner ? <MessageSquare className="size-4" /> : <Users className="size-4" />}
                              </span>
                              <span className="flex min-w-0 flex-1 flex-col">
                                <span className="w-full truncate text-sm">
                                  {c.title}
                                  {owner && c.project_id && projectNames.has(c.project_id) ? (
                                    <span
                                      className="text-xs text-muted-foreground"
                                      data-testid={`conversation-list-project-${c.conversation_id}`}
                                    >
                                      {" "}
                                      · {projectNames.get(c.project_id)}
                                    </span>
                                  ) : null}
                                  {owner && c.share_status === "shared" ? (
                                    <span
                                      className="text-xs text-muted-foreground"
                                      data-testid={`conversation-list-shared-badge-${c.conversation_id}`}
                                    >
                                      {" "}
                                      · Shared
                                    </span>
                                  ) : null}
                                </span>
                                {subtitle !== null ? (
                                  <span className="w-full truncate text-xs text-muted-foreground">{subtitle}</span>
                                ) : null}
                              </span>
                            </span>
                          </Button>
                        )}
                        {owner && renamingId !== c.conversation_id ? (
                          // LUM-1095: with a mouse, ONE "⋯" button, beside the title rather than on top
                          // of it, opens the row's actions as a menu. It always takes its width, so
                          // hovering never moves the title, and a click anywhere on the title opens the
                          // chat. Only the owner gets it: the server answers 404 to anyone else, and a
                          // household-shared row is a read-only projection.
                          <DropdownMenu>
                            <DropdownMenuTrigger
                              render={
                                <Button
                                  type="button"
                                  variant="ghost"
                                  className={cn(
                                    action,
                                    "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 data-popup-open:opacity-100 pointer-coarse:hidden",
                                    shareOpenId === c.conversation_id && "opacity-100",
                                  )}
                                  aria-label={`Actions for ${c.title}`}
                                  data-testid={`chat-row-actions-${c.conversation_id}`}
                                  onClick={clearError}
                                />
                              }
                            >
                              <MoreHorizontal className="size-3.5" aria-hidden="true" />
                            </DropdownMenuTrigger>
                            <DropdownMenuContent
                              align="end"
                              className="w-auto min-w-48"
                              // After Rename the title box has focus (`autoFocus`): move it nowhere.
                              finalFocus={() => {
                                if (!renameFromMenu.current) return true;
                                renameFromMenu.current = false;
                                return false;
                              }}
                            >
                              {menuRows(c).map((r) => (
                                <DropdownMenuItem
                                  key={r.key}
                                  variant={r.destructive === true ? "destructive" : "default"}
                                  disabled={r.disabled}
                                  data-testid={r.key === "share" ? `share-conversation-${c.conversation_id}` : undefined}
                                  onClick={r.onSelect}
                                >
                                  <r.icon aria-hidden="true" />
                                  {r.label}
                                </DropdownMenuItem>
                              ))}
                            </DropdownMenuContent>
                          </DropdownMenu>
                        ) : null}
                        {owner && renamingId !== c.conversation_id ? (
                          <Button
                            type="button"
                            variant="ghost"
                            className="hidden size-[44px] shrink-0 items-center justify-center rounded-md text-muted-foreground outline-none focus-visible:ring-3 focus-visible:ring-ring pointer-coarse:inline-flex"
                            aria-label={`Chat options for ${c.title}`}
                            aria-haspopup="dialog"
                            data-testid={`chat-row-options-${c.conversation_id}`}
                            onClick={() => {
                              clearError();
                              setOptionsFor(c);
                            }}
                          >
                            <MoreHorizontal className="size-4" aria-hidden="true" />
                          </Button>
                        ) : null}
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
      {showArchived ? (
        <Button
          ref={backButton}
          type="button"
          variant="ghost"
          size="sm"
          className="justify-start gap-2 text-xs text-muted-foreground pointer-coarse:min-h-[44px]"
          onClick={() => switchView(false)}
        >
          <ArrowLeft aria-hidden="true" />
          Back to chats
        </Button>
      ) : null}
      <h2
        ref={heading}
        id={headingId}
        tabIndex={-1}
        className={cn(
          "m-0 px-2 text-xs font-medium text-muted-foreground",
          hideHeading && !showArchived && "sr-only",
        )}
      >
        {showArchived ? "Archived" : "Chats"}
      </h2>
      {!showArchived && hasArchived ? (
        <Button
          ref={archivedRow}
          type="button"
          variant="ghost"
          size="sm"
          className="justify-start gap-2 text-xs text-muted-foreground pointer-coarse:min-h-[44px]"
          onClick={() => switchView(true)}
        >
          <Archive aria-hidden="true" />
          Archived
        </Button>
      ) : null}
      {(showArchived
        ? archivedList.isPending || (archivedList.isFetching && archivedItems.length === 0)
        : loading) && (
        <LoadingPlaceholder className="px-2">
          <SkeletonText lines={2} />
        </LoadingPlaceholder>
      )}
      <ErrorAlert error={error} className="text-xs" />
      {!showArchived && !loading && !list.isError && items.length === 0 && pinned.length === 0 && (
        <p className="m-0 px-2 text-xs text-muted-foreground">
          {hasArchived ? "All your chats are archived." : "Chats you start show up here."}
        </p>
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
      {showArchived ? (
        <>
          {!archivedList.isPending && !archivedList.isFetching && !archivedList.isError && archivedItems.length === 0 ? (
            <p className="m-0 px-2 text-xs text-muted-foreground">No archived chats.</p>
          ) : null}
          <ul className="m-0 flex list-none flex-col gap-0.5 p-0" role="list">
            {archivedItems.map((c) => renderRow(c))}
          </ul>
          {archivedList.hasNextPage ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="justify-start text-xs text-muted-foreground"
              disabled={archivedList.isFetchingNextPage}
              onClick={() => void archivedList.fetchNextPage()}
            >
              {archivedList.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          ) : null}
        </>
      ) : (
        <>
          <ul className="m-0 flex list-none flex-col gap-2 p-0" role="list">
            {pinned.length > 0 ? (
              <li className="flex flex-col gap-0.5" data-testid="pinned-chats">
                <span className="px-2 pt-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">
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
                  <span className="px-2 pt-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">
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
          {/* Hidden when it is loaded and empty; an error shows in this section only. */}
          {householdItems.length > 0 || householdError !== null ? (
            <section
              className="mt-2 flex flex-col gap-0.5"
              data-testid="household-chats"
              aria-labelledby={householdHeadingId}
            >
              <h3
                id={householdHeadingId}
                className="m-0 px-2 pt-1 text-xs font-medium tracking-wide text-muted-foreground uppercase"
              >
                Shared with the household
              </h3>
              <ErrorAlert error={householdError} className="text-xs" />
              <ul className="m-0 flex list-none flex-col gap-0.5 p-0" role="list">
                {householdItems.map((c) => renderRow(c))}
              </ul>
              {household.hasNextPage ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="justify-start text-xs text-muted-foreground"
                  disabled={household.isFetchingNextPage}
                  onClick={() => void household.fetchNextPage()}
                >
                  {household.isFetchingNextPage ? "Loading…" : "Show more"}
                </Button>
              ) : null}
            </section>
          ) : null}
        </>
      )}
      <Sheet
        open={optionsFor !== null}
        onOpenChange={(open) => {
          if (!open) closeOptions();
        }}
        onOpenChangeComplete={(open) => {
          if (open) return;
          const next = afterClose.current;
          afterClose.current = null;
          next?.();
        }}
      >
        <SheetContent
          side="bottom"
          className="gap-0"
          data-testid="chat-row-options"
          // Rename: focus goes to the title box, not back to the "⋯" (which it replaces). Read
          // when the popup unmounts, after `onOpenChangeComplete`, so it checks the box itself.
          finalFocus={() => renameInput.current ?? true}
        >
          {optionsFor !== null ? (
            <>
              <SheetHeader className="pb-2">
                <SheetTitle className="truncate">{optionsFor.title}</SheetTitle>
              </SheetHeader>
              <div className="flex flex-col gap-1 px-3 pb-2">
                {optionRows(optionsFor).map((r) => (
                  <Button
                    key={r.key}
                    type="button"
                    variant="ghost"
                    disabled={r.disabled}
                    className={cn(SHEET_ROW, r.destructive && "text-destructive hover:text-destructive")}
                    onClick={r.onSelect}
                  >
                    <r.icon aria-hidden="true" />
                    {r.label}
                  </Button>
                ))}
              </div>
            </>
          ) : null}
        </SheetContent>
      </Sheet>
      {shareDialogId !== null ? (
        <ShareChatDialog
          open
          onOpenChange={(open) => {
            if (!open) setShareDialogId(null);
          }}
          client={client}
          conversationId={shareDialogId}
        />
      ) : null}
      {moveFor !== null ? (
        <MoveToProjectDialog
          client={client}
          chat={moveFor}
          onOpenChange={(open) => {
            if (!open) setMoveFor(null);
          }}
        />
      ) : null}
      {dialog}
    </section>
  );
}

export interface ChatListPanelProps extends ConversationSidebarProps {
  /** LUM-1040: a project was chosen in the Projects block (not shown when this is not given). */
  onOpenProject?(projectId: string): void;
  /** The open project (the project page), marked in the Projects block. */
  activeProjectId?: string | null;
  /** "sidebar": the desktop sidebar slot; "drawer": the phone Chats sheet. */
  variant: "sidebar" | "drawer";
  onNewChat(): void;
  onTemporaryChat(): void;
  /** A temporary chat is open (its entry is marked). */
  temporaryActive?: boolean;
  /** The list's search words; `null` = the search is closed (LUM-1049). */
  search: string | null;
  onSearchChange(next: string | null): void;
  /** Drawer only: the account avatar's label (`account_label`, else the email). */
  accountLabel?: string;
  /** Drawer only: the avatar link was chosen. */
  onAccount?(): void;
}

const PILL = "h-11 rounded-full";

// Synthetic drag events bubble through a React portal to the chat page's drop zone: a file
// dropped on the sidebar must not attach to the open chat (stop, but never preventDefault).
const stopDrag = (e: DragEvent) => e.stopPropagation();

const SEARCH_HINT = "m-0 px-2 text-sm text-muted-foreground";

/** The chat list's search field (LUM-1049). Escape clears the words, then closes the search. */
function ChatSearchField({
  value,
  onChange,
}: {
  value: string;
  onChange(next: string | null): void;
}): JSX.Element {
  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>): void => {
    if (e.key !== "Escape") return;
    // The drawer closes on Escape too; the field takes the key first.
    e.preventDefault();
    e.stopPropagation();
    onChange(value === "" ? null : "");
  };
  return (
    <div className="flex items-center gap-2">
      <Input
        type="search"
        aria-label="Words to find in your chats"
        placeholder="Search your chats…"
        autoFocus
        maxLength={200}
        enterKeyHint="search"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={onKeyDown}
        className="min-w-0 flex-1 pointer-coarse:min-h-[44px]"
      />
      <Button
        type="button"
        variant="ghost"
        size="icon"
        aria-label="Close search"
        className="shrink-0"
        onClick={() => onChange(null)}
      >
        <X aria-hidden="true" />
      </Button>
    </div>
  );
}

/** The chat list with its "New chat" and "Temporary chat" entries (LUM-1048). */
export function ChatListPanel({
  variant,
  onNewChat,
  onTemporaryChat,
  temporaryActive = false,
  search,
  onSearchChange,
  accountLabel,
  onAccount,
  onOpenProject,
  activeProjectId = null,
  ...listProps
}: ChatListPanelProps): JSX.Element {
  const debounced = useDebounced(search ?? "", 250);
  const term = search === null ? "" : searchTerm(debounced);
  const searching = term !== "";
  const toggleSearch = (): void => onSearchChange(search === null ? "" : null);
  const temporaryRow = searching ? null : (
    <Button
      type="button"
      variant="ghost"
      aria-current={temporaryActive ? "true" : undefined}
      className={cn("w-full justify-start pointer-coarse:min-h-[44px]", temporaryActive && "bg-accent-soft text-accent-text")}
      onClick={onTemporaryChat}
    >
      <EyeOff aria-hidden="true" />
      Temporary chat
    </Button>
  );
  const newChat = (
    <Button type="button" className={cn(PILL, "min-w-0 flex-1")} onClick={onNewChat}>
      <Plus aria-hidden="true" />
      New chat
    </Button>
  );
  const searchField =
    search === null ? null : (
      <>
        <ChatSearchField value={search} onChange={onSearchChange} />
        {/* The typed words, not the debounced ones: the hint must not flash while a longer word is typed. */}
        {searchTerm(search) === "" && search.trim() !== "" ? <p className={SEARCH_HINT}>Type at least 2 letters.</p> : null}
      </>
    );
  const projectsSection =
    searching || onOpenProject === undefined ? null : (
      <ProjectsSection client={listProps.client} activeProjectId={activeProjectId} onOpenProject={onOpenProject} />
    );
  const results = searching ? (
    <ChatSearchResults
      client={listProps.client}
      term={term}
      pageSize={20}
      activeId={listProps.activeId}
      onOpen={(hit) => listProps.onOpenResult?.(hit)}
    />
  ) : null;
  if (variant === "sidebar") {
    return (
      <div
        className="flex min-h-0 flex-1 flex-col gap-2"
        onDragEnter={stopDrag}
        onDragOver={stopDrag}
        onDragLeave={stopDrag}
        onDrop={stopDrag}
      >
        <div className="flex items-center gap-2">
          {newChat}
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label="Search chats"
            aria-pressed={search !== null}
            className="shrink-0 rounded-full border border-border bg-card shadow-sm"
            onClick={toggleSearch}
          >
            <Search aria-hidden="true" />
          </Button>
        </div>
        {temporaryRow}
        {searchField}
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
          {projectsSection}
          {results ?? <ConversationSidebar {...listProps} />}
        </div>
      </div>
    );
  }
  return (
    <div
      className="flex min-h-0 flex-1 flex-col"
      onDragEnter={stopDrag}
      onDragOver={stopDrag}
      onDragLeave={stopDrag}
      onDrop={stopDrag}
    >
      <SheetAction>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Search chats"
          aria-pressed={search !== null}
          className="rounded-full border border-border bg-card shadow-sm"
          onClick={toggleSearch}
        >
          <Search aria-hidden="true" />
        </Button>
      </SheetAction>
      <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto px-3 pb-3">
        {searchField}
        {temporaryRow}
        {projectsSection}
        {results ?? <ConversationSidebar hideHeading {...listProps} />}
      </div>
      <div className="sticky bottom-0 flex items-center gap-3 border-t border-border bg-popover px-3 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
        <a
          href="/settings/profile"
          aria-label="Your account"
          title={accountLabel}
          className="inline-flex size-[44px] shrink-0 items-center justify-center rounded-full outline-none focus-visible:ring-3 focus-visible:ring-ring"
          onClick={(e: MouseEvent<HTMLAnchorElement>) => {
            if (!onAccount || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
            e.preventDefault();
            onAccount();
          }}
        >
          <Avatar>
            <AvatarFallback>{initialsFor(accountLabel ?? "")}</AvatarFallback>
          </Avatar>
        </a>
        {newChat}
      </div>
    </div>
  );
}
