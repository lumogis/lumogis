// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Open a chat at the message a search result named (LUM-1049): `/chat/<id>?m=<message id>`.
//
// The message is scrolled to the middle of the page and marked for a moment. The page does not
// follow the newest message while it does that (`stick.detach()`), and `m` leaves the URL
// afterwards, so a reload or a later refetch never scrolls again. When the match sits in an
// older version of the chat the message is not on the shown path: the chat says so and offers
// "Show that version"; it never switches by itself. A message newer than the cached detail is
// looked for once more on the server before that line is shown. Another member's shared chat
// is read-only and ignores `m`.
//
// One guard, `handledKey`: the `location.key` last scrolled to, set only at the moment of the
// scroll. A second click on the same result is a new location, so it scrolls again; while the
// other-version line is shown it stays unset, so the run after "Show that version" still scrolls.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Location, NavigateFunction } from "react-router-dom";

import type { ConversationDetail } from "../../api/conversations";
import type { StickToBottom } from "./useStickToBottom";

/** How long the found message stays marked. */
export const FOUND_MARK_MS = 2500;

export interface OpenAtMessageArgs {
  conversationId: string | undefined;
  readOnly: boolean;
  detail: ConversationDetail | undefined;
  refetchDetail(): Promise<unknown>;
  /** Ids of the saved messages that are in the page now (rows, not only the cache). */
  renderedMessageIds: ReadonlySet<string>;
  stick: Pick<StickToBottom, "attach" | "detach">;
  goToVersion(messageId: string): Promise<void>;
  location: Pick<Location, "key" | "pathname" | "search" | "state">;
  navigate: NavigateFunction;
}

export interface OpenAtMessage {
  /** The message that was just scrolled to (marked for `FOUND_MARK_MS`). */
  foundId: string | null;
  /** The message that matched in another version, while the line offering it is shown. */
  otherVersionId: string | null;
  showThatVersion(): void;
}

export function useOpenAtMessage(args: OpenAtMessageArgs): OpenAtMessage {
  const { conversationId, readOnly, detail, refetchDetail, renderedMessageIds, stick, goToVersion, location, navigate } = args;
  const anchorId = useMemo(
    () => (readOnly ? null : new URLSearchParams(location.search).get("m")),
    [location.search, readOnly],
  );
  const handledKey = useRef<string | null>(null);
  const refetchedFor = useRef<string | null>(null);
  const [refetchDone, setRefetchDone] = useState<string | null>(null);
  const [foundId, setFoundId] = useState<string | null>(null);
  const [otherVersionId, setOtherVersionId] = useState<string | null>(null);
  const markTimer = useRef<number | null>(null);
  const previousChat = useRef(conversationId);
  const { attach, detach } = stick;

  // `ChatPage` does not remount between chats and only re-attaches on a send, so a `detach()`
  // would leave every chat opened afterwards unpinned: re-attach on every chat change. With an
  // anchor, the scroll below detaches again right before it moves to the message.
  useEffect(() => {
    if (previousChat.current === conversationId) return;
    previousChat.current = conversationId;
    setFoundId(null);
    setOtherVersionId(null);
    attach();
  }, [attach, conversationId]);

  useEffect(
    () => () => {
      if (markTimer.current !== null) window.clearTimeout(markTimer.current);
    },
    [],
  );

  useEffect(() => {
    if (anchorId === null || conversationId === undefined) return;
    if (location.key === handledKey.current) return;
    if (detail === undefined || detail.conversation_id !== conversationId) return;
    const onPath = detail.messages.some((m) => m.message_id === anchorId);
    if (!onPath) {
      // The match may be newer than the cached detail: ask the server once for this location.
      if (refetchedFor.current !== location.key) {
        refetchedFor.current = location.key;
        const key = location.key;
        void Promise.resolve(refetchDetail()).finally(() => setRefetchDone(key));
        return;
      }
      if (refetchDone === location.key) {
        // The line sits above the messages: stop following the newest one so it stays in view.
        detach();
        setOtherVersionId(anchorId);
      }
      return;
    }
    if (!renderedMessageIds.has(anchorId)) return; // wait for the row to be in the page
    handledKey.current = location.key;
    setOtherVersionId(null);
    detach();
    const target = (): Element | null =>
      document.querySelector(`[data-message-id="${CSS.escape(anchorId)}"]`);
    target()?.scrollIntoView({ block: "center" });
    // Code highlighting and Markdown lay out a frame late: once more after two frames. Later
    // growth above the target is kept in place by the browser's scroll anchoring.
    requestAnimationFrame(() =>
      requestAnimationFrame(() => target()?.scrollIntoView({ block: "center" })),
    );
    setFoundId(anchorId);
    if (markTimer.current !== null) window.clearTimeout(markTimer.current);
    markTimer.current = window.setTimeout(() => setFoundId(null), FOUND_MARK_MS);
    const params = new URLSearchParams(location.search);
    params.delete("m");
    const rest = params.toString();
    void navigate(
      { pathname: location.pathname, search: rest ? `?${rest}` : "" },
      { replace: true, state: location.state },
    );
  }, [
    anchorId,
    conversationId,
    detach,
    detail,
    location.key,
    location.pathname,
    location.search,
    location.state,
    navigate,
    refetchDetail,
    refetchDone,
    renderedMessageIds,
  ]);

  const showThatVersion = useCallback(() => {
    if (otherVersionId !== null) void goToVersion(otherVersionId);
  }, [goToVersion, otherVersionId]);

  return { foundId, otherVersionId, showThatVersion };
}
