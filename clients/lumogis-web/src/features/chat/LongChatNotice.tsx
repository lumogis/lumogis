// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A quiet notice above the composer when a chat has outgrown the model (LUM-1013):
// older parts are (or soon will be) left out when Lumogis answers. Offers a new
// chat that starts from a summary. Not an alert: it appears between turns and
// never interrupts; only the "Summarising…" progress and a failure are announced.

import type { ChatMessageDTO } from "../../api/chat";
import type { ApiClient } from "../../api/client";
import { Button } from "../../components/ui/button";
import type { LongChatState } from "./answerMeta";
import { useSummaryCarryOver } from "./useSummaryCarryOver";

export const LONG_CHAT_NEAR_COPY = "This chat is getting long. Soon Lumogis will leave out older parts of it when it answers.";
export const LONG_CHAT_OVER_COPY = "This chat is long. Lumogis now leaves out older parts of it when it answers.";
export const SUMMARISING_COPY = "Summarising…";
export const SUMMARY_FAILED_COPY =
  "Couldn't summarise this chat yet. Try again in a minute, or start a new chat.";
export const SUMMARY_UNAVAILABLE_COPY = "Summaries need a local model. You can still start a new chat.";

export interface LongChatNoticeProps {
  client: ApiClient;
  conversationId: string;
  /** `near` or `over`; the page renders nothing for `none`. */
  state: Exclude<LongChatState, "none">;
  /** The summary-only seed is ready: open the new chat with it. */
  onSeed(seed: ChatMessageDTO[]): void;
  /** Nothing to summarise: open a plain new chat. */
  onPlainNewChat(): void;
  /** A new chat without a summary (after a failure). */
  onNewChat(): void;
  onDismiss(): void;
}

export function LongChatNotice({
  client,
  conversationId,
  state,
  onSeed,
  onPlainNewChat,
  onNewChat,
  onDismiss,
}: LongChatNoticeProps): JSX.Element {
  const carry = useSummaryCarryOver(client, conversationId, onSeed, onPlainNewChat);
  const working = carry.state === "working";
  return (
    <section
      aria-label="Long chat"
      data-testid="long-chat-notice"
      className="flex flex-col gap-2 rounded-xl border border-border bg-muted/40 px-3 py-2 text-sm"
    >
      <p className="m-0 text-muted-foreground">{state === "over" ? LONG_CHAT_OVER_COPY : LONG_CHAT_NEAR_COPY}</p>
      {carry.state === "failed" ? (
        <p role="alert" className="m-0 text-destructive">
          {SUMMARY_FAILED_COPY}
        </p>
      ) : null}
      {carry.state === "unavailable" ? (
        <p role="alert" className="m-0 text-destructive">
          {SUMMARY_UNAVAILABLE_COPY}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {carry.state !== "unavailable" ? (
          <Button type="button" size="sm" disabled={working} onClick={() => carry.start()}>
            Start a new chat with a summary
          </Button>
        ) : null}
        {carry.state === "failed" || carry.state === "unavailable" ? (
          <Button type="button" size="sm" variant="outline" onClick={onNewChat}>
            New chat
          </Button>
        ) : null}
        {working ? (
          <span role="status" className="text-xs text-muted-foreground">
            {SUMMARISING_COPY}
          </span>
        ) : null}
        <Button type="button" size="sm" variant="ghost" className="ml-auto" disabled={working} onClick={onDismiss}>
          Dismiss
        </Button>
      </div>
    </section>
  );
}
