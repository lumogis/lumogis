// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Share a conversation with the household (LUM-582 Rung 1). The owner shares an
// editable AI summary that becomes searchable household knowledge — a
// point-in-time snapshot. Editing the summary here never touches the owner's
// private canonical summary (server-side). A non-owner sees a read-only
// indicator. A chat Core has never summarised can't be shared yet (LUM-994): opening
// Share asks Core for the summary at once, shows "Preparing a summary…" and checks
// every 3 s for up to a minute.
//
// `ShareChatDialog` wraps it in the "Share with household" layer that the chat top bar's
// "Chat options" and the phone chat list's row options both open.

import { notifyDone } from "@/copy/feedback";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import type { ApiClient } from "../../api/client";
import {
  getConversation,
  publishConversation,
  requestChatSummary,
  unpublishConversation,
} from "../../api/conversations";
import { conversationDetailQueryKey, conversationsQueryKey } from "./useConversations";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { ErrorAlert } from "@/components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { describeError, type DescribedError } from "@/copy/errors";

export interface ShareConversationProps {
  client: ApiClient;
  conversationId: string;
  onChanged?: () => void;
}

/** How often Share re-reads the chat while its summary is being made, and for how long. */
const PREPARING_POLL_MS = 3000;
const PREPARING_MAX_MS = 60_000;

const UNAVAILABLE_COPY =
  "Lumogis can't make a summary right now, so this chat can't be shared yet. Summaries need a local model; an admin can check Admin → Diagnostics.";
// Core answers `up_to_date` / `empty` for a chat that has no summary and nothing new to
// summarise: one saved before server-side summaries (or one whose answers were all
// empty). Waiting would never end, so say what to do (LUM-994 code review).
const NO_SUMMARY_COPY =
  "This chat can't be shared yet because Lumogis has no summary of it. Send a new message in it, and it can be shared once its summary is ready.";
const NOT_READY_COPY =
  "The summary is not ready yet. Summaries wait their turn behind other background work, such as reading new documents. Try again in a few minutes.";

export function ShareConversation({
  client,
  conversationId,
  onChanged,
}: ShareConversationProps): JSX.Element | null {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [err, setErr] = useState<DescribedError | null>(null);

  // "Preparing a summary…": null until the owner opens Share on a chat with no summary.
  const [preparing, setPreparing] = useState<"waiting" | "unavailable" | "no_summary" | "timed_out" | null>(null);

  const detailQ = useQuery({
    queryKey: conversationDetailQueryKey(conversationId),
    queryFn: ({ signal }) => getConversation(client, conversationId, signal),
    refetchInterval: (q) =>
      preparing === "waiting" && q.state.data?.can_share === false ? PREPARING_POLL_MS : false,
  });

  const detail = detailQ.data;
  const shared = detail?.share_status === "shared";
  const needsSummary = detail !== undefined && detail.is_owner !== false && detail.can_share === false;

  // Ask for the summary once per open, as soon as it is clear the chat needs one.
  const askedRef = useRef(false);
  useEffect(() => {
    if (!needsSummary || askedRef.current) return;
    askedRef.current = true;
    setPreparing("waiting");
    requestChatSummary(client, conversationId)
      .then((res) => {
        if (res.status === "unavailable") setPreparing("unavailable");
        else if (res.status === "up_to_date" || res.status === "empty") setPreparing("no_summary");
      })
      .catch(() => {
        /* A failed nudge is not fatal: the 5-minute sweep summarises the chat anyway. */
      });
  }, [needsSummary, client, conversationId]);

  // Give up waiting after a minute.
  useEffect(() => {
    if (preparing !== "waiting") return;
    const timer = setTimeout(() => setPreparing("timed_out"), PREPARING_MAX_MS);
    return () => clearTimeout(timer);
  }, [preparing]);

  // Prefill the editor from the current household-facing summary when already
  // shared (so a re-share preserves the prior edit), else the AI summary.
  useEffect(() => {
    if (!editing && detail) {
      setDraft((shared ? detail.shared_summary : detail.summary) ?? detail.summary ?? "");
    }
  }, [detail, shared, editing]);

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: conversationDetailQueryKey(conversationId) });
    void qc.invalidateQueries({ queryKey: conversationsQueryKey });
    onChanged?.();
  };

  const publishM = useMutation({
    mutationFn: () => publishConversation(client, conversationId, { shared_summary: draft }),
    onSuccess: () => {
      setEditing(false);
      notifyDone("Chat shared with the household.");
      invalidate();
    },
    onError: (e) => setErr(describeError(e, { action: "share this chat" })),
  });

  const unshareM = useMutation({
    mutationFn: () => unpublishConversation(client, conversationId),
    onSuccess: () => {
      setEditing(false);
      notifyDone("Chat is no longer shared.");
      invalidate();
    },
    onError: (e) =>
      setErr(describeError(e, { action: "stop sharing this chat", trustServerMessage: true })),
  });

  if (detailQ.isPending)
    return (
      <LoadingPlaceholder label="Loading…">
        <SkeletonText lines={1} />
      </LoadingPlaceholder>
    );
  if (!detail) return null;

  // Non-owner: read-only indicator, no mutation affordance.
  if (detail.is_owner === false) {
    return (
      <div className="flex flex-col gap-2" data-testid="conversation-share-indicator">
        <Badge variant="secondary">Shared with your household</Badge>
      </div>
    );
  }

  // Owner, but Core has never summarised this chat: wait for the summary we asked for.
  if (detail.can_share === false) {
    return (
      <div className="flex flex-col gap-2" data-testid="conversation-share">
        <span className="text-sm text-muted-foreground" role="status">
          {preparing === "unavailable"
            ? UNAVAILABLE_COPY
            : preparing === "no_summary"
              ? NO_SUMMARY_COPY
              : preparing === "timed_out"
                ? NOT_READY_COPY
                : "Preparing a summary…"}
        </span>
      </div>
    );
  }

  const pending = publishM.isPending || unshareM.isPending;

  return (
    <div className="flex flex-col gap-3" data-testid="conversation-share">
      <ErrorAlert error={err} />

      {!editing ? (
        shared ? (
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="secondary" data-testid="conversation-shared-badge">
              Shared with your household
            </Badge>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={pending}
              onClick={() => {
                setErr(null);
                setEditing(true);
              }}
            >
              Edit summary
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={pending}
              data-testid="conversation-unshare"
              onClick={() => {
                setErr(null);
                unshareM.mutate();
              }}
            >
              Unshare
            </Button>
          </div>
        ) : (
          <div>
            <Button
              type="button"
              size="sm"
              disabled={pending}
              data-testid="conversation-share-start"
              onClick={() => {
                setErr(null);
                setEditing(true);
              }}
            >
              Share with your household
            </Button>
          </div>
        )
      ) : (
        <div className="flex flex-col gap-3">
          <label className="flex flex-col gap-1.5 text-sm font-medium">
            Summary shared with your household (edit if the AI got it wrong)
            <Textarea
              data-testid="conversation-share-summary"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              rows={4}
            />
          </label>
          <p className="m-0 text-xs text-muted-foreground" data-testid="conversation-snapshot-notice">
            You&apos;re sharing this as it is now — new messages won&apos;t be shared
            automatically.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              size="sm"
              disabled={pending}
              data-testid="conversation-share-confirm"
              onClick={() => {
                setErr(null);
                publishM.mutate();
              }}
            >
              {shared ? "Update shared summary" : "Share"}
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={pending} onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

export interface ShareChatDialogProps extends ShareConversationProps {
  open: boolean;
  onOpenChange(open: boolean): void;
}

/** "Share with household" as a layer (a bottom sheet on a phone, ADR 310). */
export function ShareChatDialog({ open, onOpenChange, ...shareProps }: ShareChatDialogProps): JSX.Element {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Share with household</DialogTitle>
          <DialogDescription>Choose what other members of your household can read.</DialogDescription>
        </DialogHeader>
        <ShareConversation {...shareProps} />
      </DialogContent>
    </Dialog>
  );
}
