// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The card under an answer that prepared something (LUM-1212): what it was read from, then
// the reminder, list items, note or automation. Core has done nothing: every write is this page's own
// request after a press, on the routes the Reminders, Lists and Notes pages use.

import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import type { ChatProposal, ProposalSource } from "../../api/chat";
import { setProposalState, type ConversationDetail } from "../../api/conversations";
import { useAuth } from "../../auth/AuthProvider";
import * as copy from "../../copy/proposals";
import { DraftCard } from "../reminders/ReminderCard";
import { AutomationProposal } from "./AutomationProposal";
import { ListProposal } from "./ListProposal";
import { NoteProposal } from "./NoteProposal";
import { SourceName } from "./ProposalSourceName";
import { conversationDetailQueryKey } from "./useConversations";

/** Tells Core what was done, so a reload or a second device does not offer it again. */
function useRemember(conversationId: string | null, messageId: string | null) {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  return (state: "done" | "declined"): void => {
    // A temporary chat has nothing saved to tell.
    if (conversationId === null || messageId === null) return;
    setProposalState(client, conversationId, messageId, state)
      .then(() =>
        queryClient.setQueryData<ConversationDetail>(conversationDetailQueryKey(conversationId), (old) =>
          old === undefined
            ? old
            : {
                ...old,
                messages: old.messages.map((m) =>
                  m.message_id === messageId && m.proposal
                    ? { ...m, proposal: state === "declined" ? null : { ...m.proposal, state } }
                    : m,
                ),
              },
        ),
      )
      // Nothing to say: a second press is harmless.
      .catch(() => undefined);
  };
}

function ReadFrom({ source }: { source: ProposalSource }): JSX.Element | null {
  if (source.kind === "message") return null;
  return (
    <div className="mt-2 flex w-full max-w-lg flex-col gap-1 text-sm text-muted-foreground">
      <p className="m-0 break-words">
        {source.kind === "chat" ? (
          copy.FROM_EARLIER
        ) : (
          <>
            {copy.FROM} <SourceName source={source} />
          </>
        )}
      </p>
      {source.quote ? <p className="m-0 break-words">“{source.quote}”</p> : null}
    </div>
  );
}

function doneLine(proposal: ChatProposal): string {
  if (proposal.kind === "reminder") return copy.REMINDER_DONE;
  if (proposal.kind === "note") return copy.NOTE_DONE;
  if (proposal.kind === "automation") return copy.AUTOMATION_DONE;
  return copy.LIST_DONE(proposal.lists.find((l) => l.id === proposal.list_id)?.name ?? copy.YOUR_LIST);
}

export function ProposalCard({
  proposal,
  conversationId,
  messageId,
}: {
  proposal: ChatProposal;
  conversationId: string | null;
  messageId: string | null;
}): JSX.Element | null {
  const remember = useRemember(conversationId, messageId);
  // Pressed here: the card keeps showing what happened, also once the saved copy says done.
  const [acted, setActed] = useState(false);
  const [declined, setDeclined] = useState(false);

  if (declined) return null;
  if (proposal.state === "done" && !acted) {
    return (
      <p className="m-0 mt-2 text-sm text-muted-foreground" data-testid="proposal-done">
        {doneLine(proposal)}
      </p>
    );
  }
  const done = (): void => {
    setActed(true);
    remember("done");
  };
  const no = (): void => {
    setDeclined(true);
    remember("declined");
  };
  return (
    <>
      <ReadFrom source={proposal.source} />
      {proposal.kind === "reminder" ? (
        <DraftCard key={proposal.draft.id} draft={proposal.draft} onSet={done} onNo={no} />
      ) : proposal.kind === "list" ? (
        <ListProposal proposal={proposal} onSending={() => setActed(true)} onDone={done} onNo={no} />
      ) : proposal.kind === "note" ? (
        <NoteProposal key={proposal.id} proposal={proposal} onDone={done} onNo={no} />
      ) : (
        <AutomationProposal key={proposal.id} proposal={proposal} onDone={done} onNo={no} />
      )}
    </>
  );
}
