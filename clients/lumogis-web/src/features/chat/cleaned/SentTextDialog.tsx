// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "See what was sent" (LUM-1127): the exact text behind one of the member's own answers.

import { useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";

import { getSentText } from "../../../api/cleanedChat";
import type { ApiClient } from "../../../api/client";
import { formatMessageTime } from "../messageTime";
import { SUBSCRIPTION_SENT_NOTE } from "./cleanedWords";
import { ExactMessage, SmallHeading, TEXT_BOX } from "./TextParts";

export function SentTextDialog({
  client,
  conversationId,
  messageId,
  modelName,
  usesSubscription,
  onClose,
}: {
  client: ApiClient;
  conversationId: string;
  messageId: string;
  /** A name for the model id, as the answer shows it. */
  modelName(id: string): string;
  usesSubscription(id: string): boolean;
  onClose(): void;
}): JSX.Element {
  const q = useQuery({
    queryKey: ["chat", "sent-text", conversationId, messageId],
    queryFn: () => getSentText(client, conversationId, messageId),
    gcTime: 0,
    retry: false,
  });
  const sent = q.data;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100%-2rem)] overflow-y-auto sm:max-w-2xl" data-testid="sent-text">
        <DialogHeader>
          <DialogTitle>What was sent</DialogTitle>
          <DialogDescription>
            {sent
              ? `${modelName(sent.model)} got this text on ${formatMessageTime(Date.parse(sent.sent_at), Date.now()).full}.`
              : "The text the online model got for this answer."}
          </DialogDescription>
        </DialogHeader>
        {q.isPending ? (
          <p role="status" className="m-0 text-muted-foreground">
            Loading…
          </p>
        ) : null}
        {q.isError ? (
          <div role="alert" className="flex flex-wrap items-center gap-2">
            <span>Lumogis couldn&apos;t load this text.</span>
            <Button type="button" variant="outline" size="sm" onClick={() => void q.refetch()}>
              Try again
            </Button>
          </div>
        ) : null}
        {sent ? (
          <>
            <div className={TEXT_BOX} data-testid="sent-text-body">
              {sent.text}
            </div>
            {usesSubscription(sent.model) ? (
              <p className="m-0 text-muted-foreground">{SUBSCRIPTION_SENT_NOTE}</p>
            ) : null}
            {sent.items.length > 0 ? (
              <section className="flex flex-col gap-1">
                <SmallHeading>Hidden ({sent.items.length})</SmallHeading>
                <ul className="m-0 flex list-none flex-col gap-1 p-0">
                  {sent.items.map((i) => (
                    <li key={i.label} className="break-words">
                      <span className="font-medium">{i.label}</span> stands for {i.value}
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
            <ExactMessage system={sent.system} text={sent.text} />
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
