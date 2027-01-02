// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "How Lumogis answers you" (LUM-1018): the answer style and its switch. "About you" moved to
// "What Lumogis knows about you" (LUM-1222). Core adds the text to
// every one of your chats; nobody else's chats see it. The switch is part of the form, so
// nothing is sent until Save. The page renders no h1: the Settings layout owns it.

import { notifySaved } from "@/copy/feedback";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";

import {
  MEMBER_INSTRUCTIONS_QUERY_KEY,
  charCount,
  fetchMemberInstructions,
  putMemberInstructions,
  type MemberInstructionsBody,
} from "../../api/memberInstructions";
import { ApiError } from "../../api/client";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection, Row } from "../../components/page/PageSection";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { Label } from "../../components/ui/label";
import { Switch } from "../../components/ui/switch";
import { Textarea } from "../../components/ui/textarea";

const SAVE_FAILED = "Lumogis couldn't save your instructions. Nothing was changed.";
const TOO_LONG = "Too long: keep it to 1,000 characters.";

function saveErrorText(e: unknown): string {
  return e instanceof ApiError && e.status === 422 ? TOO_LONG : SAVE_FAILED;
}

function sameBody(a: MemberInstructionsBody, b: MemberInstructionsBody): boolean {
  return a.answer_style === b.answer_style && a.enabled === b.enabled;
}

function Counter({ id, text, limit }: { id: string; text: string; limit: number }): JSX.Element {
  const n = charCount(text);
  const over = n > limit;
  return (
    <p
      id={id}
      aria-live="polite"
      className={`m-0 mt-1 text-right text-xs ${over ? "text-destructive" : "text-muted-foreground"}`}
    >
      {n.toLocaleString("en")} / {limit.toLocaleString("en")}
      {over ? " (too long)" : ""}
    </p>
  );
}

export function MeInstructionsView(): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<MemberInstructionsBody | null>(null);
  const draftRef = useRef<MemberInstructionsBody | null>(null);
  draftRef.current = draft;

  const q = useQuery({
    queryKey: MEMBER_INSTRUCTIONS_QUERY_KEY,
    queryFn: () => fetchMemberInstructions(client),
  });

  const mutation = useMutation({
    mutationFn: (body: MemberInstructionsBody) => putMemberInstructions(client, body),
    onSuccess: (data, sent) => {
      queryClient.setQueryData(MEMBER_INSTRUCTIONS_QUERY_KEY, data);
      // Text typed while the save was in flight stays in the form, still unsaved.
      const latest = draftRef.current;
      const unchanged = latest === null || sameBody(latest, sent);
      if (unchanged) setDraft(null);
      if (unchanged) notifySaved();
    },
  });

  if (q.isLoading) {
    return (
      <LoadingPlaceholder label="Loading your instructions…">
        <SkeletonText lines={4} />
      </LoadingPlaceholder>
    );
  }
  if (q.isError) {
    return (
      <ErrorState
        message="Lumogis couldn't load your instructions."
        onRetry={() => void q.refetch()}
      />
    );
  }

  const data = q.data!;
  const stored = {
    answer_style: data.answer_style,
    enabled: data.enabled,
  };
  const current = { ...stored, ...draft };
  const limitStyle = data.limits.answer_style;
  const tooLong = charCount(current.answer_style) > limitStyle;
  const dirty =
    current.answer_style !== stored.answer_style ||
    current.enabled !== stored.enabled;

  function edit(patch: Partial<MemberInstructionsBody>): void {
    if (!mutation.isPending) mutation.reset();
    setDraft({ ...current, ...patch });
  }

  return (
    <section>
      <p className="m-0 mb-4 text-sm text-muted-foreground">
        About you is now on{" "}
        <Link to="/settings/facts" className="text-accent-text underline underline-offset-2">
          What Lumogis knows about you
        </Link>
        .
      </p>
      <PageSection title="How Lumogis should answer">
        <Label htmlFor="answer-style" className="sr-only">
          How Lumogis should answer
        </Label>
        <Textarea
          id="answer-style"
          value={current.answer_style}
          onChange={(e) => edit({ answer_style: e.target.value })}
          placeholder="Keep answers short, use metric units, and say when you're unsure."
          aria-describedby="answer-style-example"
          aria-invalid={charCount(current.answer_style) > limitStyle}
        />
        <p id="answer-style-example" className="m-0 mt-1 text-xs text-muted-foreground">
          For example: how long, how formal, which units, which language.
        </p>
        <Counter id="answer-style-count" text={current.answer_style} limit={limitStyle} />
      </PageSection>

      <PageSection title="Use it">
        <dl className="m-0">
          <Row label="Use these in my chats">
            <Switch
              id="instructions-enabled"
              checked={current.enabled}
              onCheckedChange={(c) => edit({ enabled: c })}
              aria-label="Use these in my chats"
              aria-describedby="instructions-enabled-note"
            />
          </Row>
        </dl>
        <p id="instructions-enabled-note" className="m-0 mt-2 text-sm text-muted-foreground">
          When this is off, Lumogis keeps what you wrote here but doesn&apos;t use it.
        </p>
        <p className="m-0 mt-3 text-sm text-muted-foreground">
          Other members can&apos;t see these. Lumogis adds them to your chats so the AI can take
          them into account. They are part of your data download, and a household admin can
          include them when downloading your data for you. If an online AI service answers (see{" "}
          <Link to="/settings/models" className="text-accent-text underline underline-offset-2">
            AI models
          </Link>
          ), they are sent to that service with your message.
        </p>
        <div className="mt-4 flex items-center gap-3">
          <Button
            type="button"
            disabled={mutation.isPending || !dirty || tooLong}
            onClick={() => mutation.mutate(current)}
          >
            Save
          </Button>
        </div>
        {tooLong ? (
          <p role="alert" className="m-0 mt-2 text-sm text-destructive">
            {TOO_LONG}
          </p>
        ) : null}
        {mutation.isError ? (
          <Alert variant="destructive" className="mt-3">
            <AlertDescription>{saveErrorText(mutation.error)}</AlertDescription>
          </Alert>
        ) : null}
      </PageSection>
    </section>
  );
}
