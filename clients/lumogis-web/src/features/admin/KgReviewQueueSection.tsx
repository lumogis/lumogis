// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Knowledge graph → "Needs a decision" (LUM-960). The review queue the
// legacy graph page used to show: entries Lumogis is unsure about, pairs that may be
// the same, links that break a rule, and entries linked to nothing. An admin sees
// every member's waiting entries, with the owner's email, and decides them. The
// words live in kgAdminCopy.ts; nothing the server says is shown (ADR 299).

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { notifyDone } from "@/copy/feedback";

import {
  decideReviewItem,
  fetchReviewQueue,
  KG_JOBS_QUERY_KEY,
  REVIEW_QUEUE_LIMIT,
  REVIEW_QUEUE_QUERY_KEY,
  type ReviewAction,
  type ReviewQueueItem,
} from "../../api/kgAdmin";
import { useAuth } from "../../auth/AuthProvider";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { EmptyState } from "../../components/page/EmptyState";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { describeError, type DescribedError } from "../../copy/errors";
import { help } from "../../copy/help";
import { kindNoun } from "../entities/EntityKindDialog";
import type { UserRow } from "../_shared/UserPicker";
import {
  DECIDE_CODES,
  DECIDE_STATUSES,
  mentionedPhrase,
  ownerLabel,
  ruleSentence,
} from "./kgAdminCopy";

const itemKey = (i: ReviewQueueItem): string => `${i.item_type}:${i.item_id}`;

function itemName(i: ReviewQueueItem): string {
  if (i.item_type === "staged_entity" || i.item_type === "orphan_entity") return i.entity.name;
  return "";
}

export function KgReviewQueueSection(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const { confirm, dialog } = useConfirm();
  const [message, setMessage] = useState<DescribedError | null>(null);

  const queueQ = useQuery({
    queryKey: REVIEW_QUEUE_QUERY_KEY,
    queryFn: ({ signal }) => fetchReviewQueue(client, signal),
  });
  const items = queueQ.data?.items ?? [];
  const usersQ = useQuery({
    queryKey: ["admin", "users"],
    queryFn: () => client.getJson<UserRow[]>("/api/v1/admin/users"),
    enabled: items.length > 0,
  });

  const refresh = (): void => {
    void qc.invalidateQueries({ queryKey: REVIEW_QUEUE_QUERY_KEY });
    void qc.invalidateQueries({ queryKey: ["kg", "entities"] });
    void qc.invalidateQueries({ queryKey: KG_JOBS_QUERY_KEY });
  };

  const decide = useMutation({
    mutationFn: (v: { item: ReviewQueueItem; action: ReviewAction }) =>
      decideReviewItem(client, v.item.item_type, v.item.item_id, v.action),
    onSuccess: () => {
      setMessage(null);
      notifyDone("Done.");
      refresh();
    },
    onError: (e) => {
      setMessage(
        describeError(e, { action: "save that decision", codes: DECIDE_CODES, statuses: DECIDE_STATUSES }),
      );
      // Someone else decided it first: the list on screen is stale.
      void qc.invalidateQueries({ queryKey: REVIEW_QUEUE_QUERY_KEY });
    },
  });

  const inFlight = decide.isPending ? itemKey(decide.variables.item) : null;

  const act = (item: ReviewQueueItem, action: ReviewAction): void => {
    setMessage(null);
    decide.mutate({ item, action });
  };

  const discard = async (item: ReviewQueueItem): Promise<void> => {
    const name = itemName(item);
    const ok = await confirm({
      title: `Discard ${name}?`,
      description: `Lumogis drops this entry. It can come back if a new document mentions it.`,
      confirmLabel: "Discard",
    });
    if (ok) act(item, "discard");
  };

  return (
    <div data-testid="kg-review-queue">
      <PageSection title="Needs a decision" info={help.knowledgeGraph.reviewQueue}>
        <ErrorAlert error={message} className="mb-3" />
        {queueQ.isPending ? (
          <LoadingPlaceholder label="Loading what is waiting…">
            <SkeletonText lines={3} />
          </LoadingPlaceholder>
        ) : null}
        {queueQ.isError ? (
          <ErrorState
            message="Lumogis couldn't load the entries waiting for a decision."
            onRetry={() => void queueQ.refetch()}
          />
        ) : null}
        {queueQ.data && items.length === 0 ? (
          <EmptyState className="py-4" title="Nothing needs a decision." />
        ) : null}
        {items.length > 0 ? (
          <ul className="m-0 flex list-none flex-col divide-y divide-border p-0" role="list">
            {items.map((item) => (
              <QueueRow
                key={itemKey(item)}
                item={item}
                owner={ownerLabel(item.user_id, usersQ.data)}
                busy={inFlight === itemKey(item)}
                onAct={(action) => act(item, action)}
                onDiscard={() => void discard(item)}
              />
            ))}
          </ul>
        ) : null}
        {items.length === REVIEW_QUEUE_LIMIT ? (
          <p className="m-0 mt-3 text-xs text-muted-foreground">
            Showing the first {REVIEW_QUEUE_LIMIT}. More appear as you decide these.
          </p>
        ) : null}
      </PageSection>
      {dialog}
    </div>
  );
}

function QueueRow({
  item,
  owner,
  busy,
  onAct,
  onDiscard,
}: {
  item: ReviewQueueItem;
  owner: string;
  busy: boolean;
  onAct: (action: ReviewAction) => void;
  onDiscard: () => void;
}): JSX.Element {
  let heading: string | null = null;
  let text: string;
  let buttons: JSX.Element;
  const btn = (label: string, onClick: () => void, variant: "default" | "outline" = "outline") => (
    <Button type="button" size="sm" variant={variant} disabled={busy} onClick={onClick}>
      {label}
    </Button>
  );

  switch (item.item_type) {
    case "ambiguous_entity":
      heading = "Are these the same?";
      text = `${item.candidate_a.name} (${kindNoun(item.candidate_a.entity_type)}) and ${item.candidate_b.name} (${kindNoun(item.candidate_b.entity_type)})`;
      buttons = (
        <>
          {btn("Same, merge them", () => onAct("merge"), "default")}
          {btn("Different", () => onAct("distinct"))}
        </>
      );
      break;
    case "staged_entity":
      text = `Lumogis isn't sure about ${item.entity.name} (${kindNoun(item.entity.entity_type)}), ${mentionedPhrase(item.entity.mention_count)}.`;
      buttons = (
        <>
          {btn("Keep", () => onAct("promote"), "default")}
          {btn("Discard", onDiscard)}
        </>
      );
      break;
    case "constraint_violation":
      text = ruleSentence(item.violation.rule_name);
      buttons = btn("Dismiss", () => onAct("suppress"));
      break;
    case "orphan_entity":
      text = `${item.entity.name} isn't linked to anything.`;
      buttons = btn("Dismiss", () => onAct("dismiss"));
      break;
  }

  return (
    <li className="flex flex-col gap-2 py-3 text-sm">
      <div className="min-w-0">
        {heading ? <p className="m-0 font-medium">{heading}</p> : null}
        <p className="m-0 break-words">{text}</p>
        {owner ? <p className="m-0 text-xs text-muted-foreground">{owner}</p> : null}
      </div>
      <div className="flex flex-wrap gap-2">{buttons}</div>
    </li>
  );
}
