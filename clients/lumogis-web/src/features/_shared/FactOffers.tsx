// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Things Lumogis noticed and has not saved (LUM-1222): on the page, and under the last answer of
// the chat they came from. Each sentence can be changed first; nothing is saved without Keep.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";

import {
  FACTS_QUERY_KEY,
  dismissOffer,
  factOffersQueryKey,
  fetchFactOffers,
  fetchFacts,
  keepOffer,
  type FactOffer,
} from "../../api/facts";
import { ApiError } from "../../api/client";
import { MEMBER_INSTRUCTIONS_QUERY_KEY, fetchMemberInstructions } from "../../api/memberInstructions";
import { useAuth } from "../../auth/AuthProvider";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import * as copy from "../../copy/facts";

export function NotUsedNote(): JSX.Element {
  return (
    <>
      {copy.NOT_USED_BEFORE}
      <Link to={copy.FACTS_PATH} className="text-accent-text underline underline-offset-2">
        {copy.FACTS_PAGE_TITLE}
      </Link>
      .
    </>
  );
}

/** Whether "Use this in my chats" is on; unknown (loading, failed) counts as on. */
function useFactsUsed(): boolean {
  const { client } = useAuth();
  const q = useQuery({
    queryKey: MEMBER_INSTRUCTIONS_QUERY_KEY,
    queryFn: () => fetchMemberInstructions(client),
    staleTime: 5 * 60_000,
  });
  return q.data?.use_facts !== false;
}

function Offer({ offer, limit, showChat, onDone }: {
  offer: FactOffer;
  limit: number;
  showChat: boolean;
  onDone: (kept: boolean) => void;
}): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [text, setText] = useState(offer.text);
  const act = useMutation({
    mutationFn: async (keep: boolean) => {
      if (!keep) return dismissOffer(client, offer.id);
      await keepOffer(client, offer.id, text.trim() === offer.text ? undefined : text.trim());
    },
    onSuccess: async (_data, keep) => {
      onDone(keep);
      await queryClient.invalidateQueries({ queryKey: FACTS_QUERY_KEY });
      await queryClient.invalidateQueries({ queryKey: MEMBER_INSTRUCTIONS_QUERY_KEY });
    },
  });
  const full = act.error instanceof ApiError && (act.error.code === "too_many_facts" || act.error.detail.includes("too_many_facts"));
  return (
    <li className="flex flex-col gap-2 rounded-lg border border-border p-3" data-testid="fact-offer">
      <Input
        aria-label="Fact Lumogis noticed"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      {showChat && offer.conversation_id != null && offer.title != null ? (
        <p className="m-0 text-xs break-words text-muted-foreground">
          From the chat{" "}
          <Link to={`/chat/${encodeURIComponent(offer.conversation_id)}`} className="underline underline-offset-2">
            {offer.title || "without a title"}
          </Link>
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="sm"
          disabled={act.isPending || text.trim() === "" || [...text.trim()].length > limit}
          onClick={() => act.mutate(true)}
        >
          Keep
        </Button>
        <Button type="button" size="sm" variant="outline" disabled={act.isPending} onClick={() => act.mutate(false)}>
          No
        </Button>
      </div>
      {[...text.trim()].length > limit ? (
        <p role="alert" className="m-0 text-sm text-destructive">Too long: keep it to {limit} characters.</p>
      ) : null}
      {act.isError ? (
        <p role="alert" className="m-0 text-sm text-destructive">
          {full ? "You have reached the limit of facts. Delete one first." : copy.CHANGE_FAILED}
        </p>
      ) : null}
    </li>
  );
}

export function FactOffers({
  offers,
  limit = 300,
  showChat = false,
}: {
  offers: FactOffer[];
  limit?: number;
  showChat?: boolean;
}): JSX.Element | null {
  const used = useFactsUsed();
  const [done, setDone] = useState<"kept" | "refused" | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  if (offers.length === 0 && done === null) return null;
  const finished = (kept: boolean): void => {
    setDone(kept ? "kept" : "refused");
    // The card goes away: keep the keyboard here.
    boxRef.current?.focus();
  };
  return (
    <div ref={boxRef} tabIndex={-1} className="flex flex-col gap-2" data-testid="fact-offers">
      {offers.length > 0 ? (
        <>
          <p className="m-0 text-sm text-muted-foreground">{copy.noticedLine(offers.length)} Nothing is saved yet.</p>
          <ul className="m-0 flex list-none flex-col gap-2 p-0">
            {offers.map((o) => (
              <Offer key={o.id} offer={o} limit={limit} showChat={showChat} onDone={finished} />
            ))}
          </ul>
        </>
      ) : null}
      <p role="status" className="m-0 text-sm text-muted-foreground">
        {done === "kept" ? used ? "Saved." : <NotUsedNote /> : done === "refused" ? "Not saved." : ""}
      </p>
    </div>
  );
}

/** Under the last answer: the offers from this chat. A failed read shows nothing. */
export function ChatFactOffers({ conversationId }: { conversationId: string }): JSX.Element | null {
  const { client } = useAuth();
  const q = useQuery({
    queryKey: factOffersQueryKey(conversationId),
    queryFn: () => fetchFactOffers(client, conversationId),
    refetchOnMount: "always",
    retry: false,
  });
  return <FactOffers key={conversationId} offers={q.data?.offers ?? []} />;
}

/** One line on the empty chat page. */
export function FactOffersLine(): JSX.Element | null {
  const { client } = useAuth();
  const q = useQuery({
    queryKey: FACTS_QUERY_KEY,
    queryFn: () => fetchFacts(client),
    refetchOnMount: "always",
    retry: false,
  });
  const n = q.data?.offers?.length ?? 0;
  if (n === 0) return null;
  return (
    <p className="m-0 text-center text-xs text-muted-foreground" data-testid="fact-offers-line">
      {copy.noticedLine(n)}{" "}
      <Link
        to={copy.FACTS_PATH}
        className="text-accent-text underline underline-offset-2 pointer-coarse:inline-flex pointer-coarse:min-h-[44px] pointer-coarse:items-center"
      >
        {copy.NOTICED_LINK}
      </Link>
    </p>
  );
}
