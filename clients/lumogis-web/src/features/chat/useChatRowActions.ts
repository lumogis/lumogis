// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Rename, pin, archive and delete one chat (LUM-1047). Lifted out of ConversationSidebar so the chat
// page's top bar ("Chat options") and the sidebar do the same thing with the same wording
// for the same failure. Each consumer has its OWN `actionError` / `partialToast` state (the
// sidebar and the top bar can be mounted together on a wide screen, and each reports only
// what it started); the TanStack Query cache is the shared truth. Do not lift this into a
// context.
//
// `useConfirm()` lives here, so EVERY consumer must render the returned `dialog`: without
// it `remove()` waits on a confirmation nobody sees.

import { useMutation, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { useCallback, useState, type ReactNode } from "react";

import { useConfirm } from "@/components/page/ConfirmDialog";
import { describeError, type DescribedError } from "@/copy/errors";
import { notifyDone } from "@/copy/feedback";

import { ApiError, type ApiClient } from "../../api/client";
import {
  deleteConversation,
  renameConversation,
  setArchived,
  setPinned,
  type ConversationDetail,
  type ConversationListResponse,
} from "../../api/conversations";
import {
  archivedConversationListQueryKey,
  conversationDetailQueryKey,
  conversationListQueryKey,
  invalidateConversation,
} from "./useConversations";

export const TOO_MANY_PINNED_COPY = "You can pin up to 50 chats. Unpin one first.";

/** A fixed sentence in the shape the error alert shows. */
export function plainError(message: string): DescribedError {
  return { message, details: null, code: null, status: null };
}

type ListData = InfiniteData<ConversationListResponse, string | undefined>;

/** The cached lists that hold the caller's own rows. */
const OWN_LIST_KEYS = [conversationListQueryKey, archivedConversationListQueryKey] as const;

function withTitle(data: ListData | undefined, conversationId: string, title: string): ListData | undefined {
  if (data === undefined) return data;
  return {
    ...data,
    pages: data.pages.map((page) => ({
      ...page,
      conversations: page.conversations.map((c) => (c.conversation_id === conversationId ? { ...c, title } : c)),
      pinned: page.pinned?.map((c) => (c.conversation_id === conversationId ? { ...c, title } : c)),
    })),
  };
}

function withoutConversation(data: ListData | undefined, conversationId: string): ListData | undefined {
  if (data === undefined) return data;
  return {
    ...data,
    pages: data.pages.map((page) => ({
      ...page,
      conversations: page.conversations.filter((c) => c.conversation_id !== conversationId),
      pinned: page.pinned?.filter((c) => c.conversation_id !== conversationId),
    })),
  };
}

export interface UseChatRowActionsOptions {
  client: ApiClient;
  /** A chat was deleted; the page closes it when it was the open one. */
  onDeleted?(conversationId: string): void;
}

export interface ChatRowActions {
  rename(id: string, title: string): void;
  togglePin(id: string, pinned: boolean): void;
  /** `archived` true archives the chat, false brings it back. */
  toggleArchive(id: string, archived: boolean): void;
  /** Asks first. Resolves true when the chat was deleted. */
  remove(id: string): Promise<boolean>;
  /** The confirmation dialog: render it. */
  dialog: ReactNode;
  pinPending: boolean;
  archivePending: boolean;
  actionError: DescribedError | null;
  clearError(): void;
  partialToast: string | null;
  clearPartialToast(): void;
}

export function useChatRowActions({ client, onDeleted }: UseChatRowActionsOptions): ChatRowActions {
  const qc = useQueryClient();
  const { confirm, dialog } = useConfirm();
  const [actionError, setActionError] = useState<DescribedError | null>(null);
  const [partialToast, setPartialToast] = useState<string | null>(null);

  const renameM = useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) => renameConversation(client, id, title),
    onMutate: async ({ id, title }) => {
      await qc.cancelQueries({ queryKey: conversationListQueryKey });
      await qc.cancelQueries({ queryKey: conversationDetailQueryKey(id) });
      const previous = OWN_LIST_KEYS.map((key) => [key, qc.getQueryData<ListData>(key)] as const);
      const previousDetail = qc.getQueryData<ConversationDetail>(conversationDetailQueryKey(id));
      for (const key of OWN_LIST_KEYS) qc.setQueryData<ListData>(key, (old) => withTitle(old, id, title));
      // The chat page's top bar reads the detail, not the list.
      if (previousDetail !== undefined) {
        qc.setQueryData<ConversationDetail>(conversationDetailQueryKey(id), { ...previousDetail, title });
      }
      return { previous, previousDetail };
    },
    onError: (_err, { id }, context) => {
      for (const [key, data] of context?.previous ?? []) {
        if (data !== undefined) qc.setQueryData(key, data);
      }
      if (context?.previousDetail !== undefined) qc.setQueryData(conversationDetailQueryKey(id), context.previousDetail);
      setActionError(plainError("Could not rename this chat. Try again."));
    },
    onSettled: (_data, _err, { id }) => {
      void invalidateConversation(qc, id);
    },
  });

  // LUM-1014: pin or unpin; the list is read again (no optimistic move: Core decides the order).
  const pinM = useMutation({
    mutationFn: ({ id, pinned }: { id: string; pinned: boolean }) => setPinned(client, id, pinned),
    onError: (err) => {
      setActionError(
        plainError(
          err instanceof ApiError && err.status === 409 ? TOO_MANY_PINNED_COPY : "Could not change this pin. Try again.",
        ),
      );
    },
    onSettled: (_data, _err, { id }) => {
      void invalidateConversation(qc, id);
    },
  });

  const archiveM = useMutation({
    mutationFn: ({ id, archived }: { id: string; archived: boolean }) => setArchived(client, id, archived),
    onSuccess: (_data, { archived }) => {
      notifyDone(archived ? "Chat archived. You find it under Archived." : "Chat is back in your list.");
    },
    onError: (_err, { archived }) => {
      setActionError(
        plainError(
          archived ? "Could not archive this chat. Try again." : "Could not bring this chat back. Try again.",
        ),
      );
    },
    onSettled: (_data, _err, { id }) => {
      void invalidateConversation(qc, id);
    },
  });

  const rename = useCallback(
    (id: string, title: string) => {
      setActionError(null);
      renameM.mutate({ id, title });
    },
    [renameM],
  );

  const togglePin = useCallback(
    (id: string, pinned: boolean) => {
      setActionError(null);
      pinM.mutate({ id, pinned });
    },
    [pinM],
  );

  const toggleArchive = useCallback(
    (id: string, archived: boolean) => {
      setActionError(null);
      archiveM.mutate({ id, archived });
    },
    [archiveM],
  );

  const remove = useCallback(
    async (conversationId: string): Promise<boolean> => {
      const ok = await confirm({
        title: "Delete this chat?",
        description: "It is deleted for good, with its messages and what Lumogis learned only from it.",
        confirmLabel: "Delete chat",
      });
      if (!ok) return false;
      setActionError(null);
      try {
        const res = await deleteConversation(client, conversationId);
        for (const key of OWN_LIST_KEYS) {
          qc.setQueryData<ListData>(key, (old) => withoutConversation(old, conversationId));
        }
        qc.removeQueries({ queryKey: conversationDetailQueryKey(conversationId) });
        void invalidateConversation(qc, null);
        if (res.partial) {
          setPartialToast("Deletion incomplete — some copies may remain. Tap to retry.");
        }
        onDeleted?.(conversationId);
        return true;
      } catch (err) {
        setActionError(describeError(err, { action: "delete this chat" }));
        return false;
      }
    },
    [client, confirm, onDeleted, qc],
  );

  const clearError = useCallback(() => setActionError(null), []);
  const clearPartialToast = useCallback(() => setPartialToast(null), []);

  return {
    rename,
    togglePin,
    toggleArchive,
    remove,
    dialog,
    pinPending: pinM.isPending,
    archivePending: archiveM.isPending,
    actionError,
    clearError,
    partialToast,
    clearPartialToast,
  };
}
