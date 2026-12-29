// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "What Lumogis knows about you" (LUM-1222): the facts with their source, what Lumogis noticed,
// a box to add one, the About you text and the switches. The page renders no h1: the Settings
// layout owns it.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import {
  FACTS_QUERY_KEY,
  addFact,
  deleteFact,
  fetchFacts,
  patchFact,
  type Fact,
} from "../../api/facts";
import { ApiError } from "../../api/client";
import {
  MEMBER_INSTRUCTIONS_QUERY_KEY,
  charCount,
  fetchMemberInstructions,
  putMemberInstructions,
  type MemberInstructions,
  type MemberInstructionsBody,
} from "../../api/memberInstructions";
import { useAuth } from "../../auth/AuthProvider";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection, Row } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { Switch } from "../../components/ui/switch";
import { Textarea } from "../../components/ui/textarea";
import * as copy from "../../copy/facts";
import { notifySaved } from "../../copy/feedback";
import { randomUuid } from "../../util/uuid";
import { FactOffers, NotUsedNote } from "../_shared/FactOffers";
import { FactRow } from "./FactRow";

const ABOUT_FAILED = "Lumogis couldn't save About you. Nothing was changed.";
const ABOUT_TOO_LONG = "Too long: keep it to 1,000 characters.";

function isTooMany(e: unknown): boolean {
  return e instanceof ApiError && (e.code === "too_many_facts" || e.detail.includes("too_many_facts"));
}

function Alert({ children }: { children: string }): JSX.Element {
  return (
    <p role="alert" className="m-0 mt-2 text-sm text-destructive">
      {children}
    </p>
  );
}

function AboutYou({ stored, limit }: { stored: string; limit: number }): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const draftRef = useRef<string | null>(null);
  draftRef.current = draft;
  const save = useMutation({
    mutationFn: (about_you: string) => putMemberInstructions(client, { about_you }),
    onSuccess: (data, sent) => {
      queryClient.setQueryData(MEMBER_INSTRUCTIONS_QUERY_KEY, data);
      // Text typed while the save was in flight stays in the box, still unsaved.
      if (draftRef.current === null || draftRef.current === sent) {
        setDraft(null);
        notifySaved();
      }
    },
  });
  const current = draft ?? stored;
  const n = charCount(current);
  const tooLong = n > limit;
  return (
    <PageSection title="About you">
      <Label htmlFor="about-you" className="sr-only">
        About you
      </Label>
      <Textarea
        id="about-you"
        value={current}
        onChange={(e) => {
          if (!save.isPending) save.reset();
          setDraft(e.target.value);
        }}
        placeholder="I'm a nurse working shifts. We have two kids at the local primary school."
        aria-describedby="about-you-example"
        aria-invalid={tooLong}
      />
      <p id="about-you-example" className="m-0 mt-1 text-xs text-muted-foreground">
        For example: your work, who lives with you, what you use Lumogis for.
      </p>
      <p
        id="about-you-count"
        aria-live="polite"
        className={`m-0 mt-1 text-right text-xs ${tooLong ? "text-destructive" : "text-muted-foreground"}`}
      >
        {n.toLocaleString("en")} / {limit.toLocaleString("en")}
        {tooLong ? " (too long)" : ""}
      </p>
      <Button
        type="button"
        disabled={save.isPending || current === stored || tooLong}
        onClick={() => save.mutate(current)}
      >
        Save
      </Button>
      {tooLong ? <Alert>{ABOUT_TOO_LONG}</Alert> : null}
      {save.isError ? (
        <Alert>{save.error instanceof ApiError && save.error.status === 422 ? ABOUT_TOO_LONG : ABOUT_FAILED}</Alert>
      ) : null}
    </PageSection>
  );
}

function Switches({ data, canNotice }: { data: MemberInstructions; canNotice: boolean }): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: (body: MemberInstructionsBody) => putMemberInstructions(client, body),
    onSuccess: (next) => {
      queryClient.setQueryData(MEMBER_INSTRUCTIONS_QUERY_KEY, next);
      notifySaved();
    },
  });
  return (
    <PageSection title="Switches">
      <dl className="m-0">
        <Row label={copy.USE_LABEL}>
          <Switch
            checked={data.use_facts}
            disabled={save.isPending}
            onCheckedChange={(c) => save.mutate({ use_facts: c })}
            aria-label={copy.USE_LABEL}
          />
        </Row>
        <Row label={copy.NOTICE_LABEL}>
          <Switch
            checked={data.notice_facts}
            disabled={save.isPending}
            onCheckedChange={(c) => save.mutate({ notice_facts: c })}
            aria-label={copy.NOTICE_LABEL}
            aria-describedby="notice-note"
          />
        </Row>
      </dl>
      <p id="notice-note" className="m-0 mt-2 text-sm text-muted-foreground">
        {canNotice ? copy.NOTICE_NOTE : copy.CANNOT_NOTICE}
      </p>
      <p className="m-0 mt-3 text-sm text-muted-foreground">
        Other members can&apos;t see these unless you share a fact. They are part of your data download, and a
        household admin can include them when downloading your data for you. If an online AI service answers (see{" "}
        <Link to="/settings/models" className="text-accent-text underline underline-offset-2">
          AI models
        </Link>
        ), About you and your facts are sent to that service with your message.
      </p>
      {save.isError ? <Alert>{copy.CHANGE_FAILED}</Alert> : null}
    </PageSection>
  );
}

export function MeFactsView(): JSX.Element {
  // The last offer's "Saved." stays, and so does the keyboard's place.
  const sawOffers = useRef(false);
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const { confirm, dialog } = useConfirm();
  const facts = useQuery({ queryKey: FACTS_QUERY_KEY, queryFn: () => fetchFacts(client), refetchOnMount: "always" });
  const settings = useQuery({
    queryKey: MEMBER_INSTRUCTIONS_QUERY_KEY,
    queryFn: () => fetchMemberInstructions(client),
  });
  const [text, setText] = useState("");
  const [saved, setSaved] = useState(false);
  const [status, setStatus] = useState("");
  const pendingId = useRef<string | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  /** After a delete: the fact to focus next, or "" for the add box. */
  const [focusNext, setFocusNext] = useState<{ gone: string; next: string } | null>(null);

  const refresh = async (): Promise<void> => {
    await queryClient.invalidateQueries({ queryKey: FACTS_QUERY_KEY });
    await queryClient.invalidateQueries({ queryKey: MEMBER_INSTRUCTIONS_QUERY_KEY });
  };
  const add = useMutation({
    mutationFn: (value: string) => {
      pendingId.current ??= randomUuid();
      return addFact(client, pendingId.current, value);
    },
    onSuccess: async () => {
      pendingId.current = null;
      setText("");
      setSaved(true);
      await refresh();
    },
  });
  const change = useMutation({
    mutationFn: ({ id, patch }: { id: string; patch: { text?: string; shared?: boolean } }) =>
      patchFact(client, id, patch),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: (id: string) => deleteFact(client, id),
    onSuccess: refresh,
  });

  const list = facts.data?.facts;
  useEffect(() => {
    if (focusNext === null || list === undefined || list.some((f) => f.id === focusNext.gone)) return;
    // After the dialog has given focus back.
    const timer = window.setTimeout(() => {
      const row = focusNext.next
        ? listRef.current?.querySelector<HTMLElement>(`[data-fact-id="${CSS.escape(focusNext.next)}"] button`)
        : null;
      (row ?? document.getElementById("add-fact"))?.focus();
      setFocusNext(null);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [focusNext, list]);

  if (facts.isLoading || settings.isLoading) {
    return (
      <LoadingPlaceholder label="Loading what Lumogis knows about you…">
        <SkeletonText lines={4} />
      </LoadingPlaceholder>
    );
  }
  if (facts.isError || settings.isError || !facts.data || !settings.data) {
    return (
      <ErrorState
        message="Lumogis couldn't load what it knows about you."
        onRetry={() => {
          void facts.refetch();
          void settings.refetch();
        }}
      />
    );
  }

  if (facts.data.offers.length > 0) sawOffers.current = true;
  const { offers, limits, can_notice: canNotice } = facts.data;
  const all = facts.data.facts;
  const use = settings.data.use_facts;
  const tooLong = charCount(text.trim()) > limits.text;
  const busy = change.isPending || remove.isPending;

  async function share(fact: Fact, shared: boolean): Promise<void> {
    if (
      shared &&
      !(await confirm({
        title: "Share this with the household?",
        description: (
          <>
            <p className="m-0 break-words">“{fact.text}”</p>
            <p className="m-0 mt-2">{copy.SHARE_SENTENCE}</p>
          </>
        ),
        confirmLabel: "Share",
        destructive: false,
      }))
    )
      return;
    setStatus("");
    change.mutate(
      { id: fact.id, patch: { shared } },
      { onSuccess: () => setStatus(shared ? "Shared with the household." : "No longer shared.") },
    );
  }

  async function ask(fact: Fact): Promise<void> {
    const ok = await confirm({
      title: "Delete this fact?",
      description: (
        <>
          <p className="m-0 break-words">“{fact.text}”</p>
          {fact.source.kind !== "typed" && fact.source.conversation_id != null ? <p className="m-0 mt-2">{copy.CHAT_STAYS}</p> : null}
        </>
      ),
      confirmLabel: "Delete fact",
    });
    if (!ok) return;
    setStatus("");
    const own = all.filter((f) => f.mine);
    const at = own.findIndex((f) => f.id === fact.id);
    const next = (own[at + 1] ?? own[at - 1])?.id ?? "";
    remove.mutate(fact.id, {
      onSuccess: () => {
        setStatus("Fact deleted.");
        setFocusNext({ gone: fact.id, next });
      },
    });
  }

  return (
    <section>
      {!use ? (
        <p className="m-0 mb-4 text-sm font-medium" data-testid="facts-off">
          {copy.SWITCHED_OFF}
        </p>
      ) : null}
      <PageSection title="Facts">
        {all.length === 0 ? (
          <p className="m-0 text-sm text-muted-foreground">
            Nothing yet. In a chat, write “Remember that …”, or add a fact below.
          </p>
        ) : (
          <ul ref={listRef} className="m-0 list-none p-0">
            {all.map((f) => (
              <FactRow
                key={f.id}
                fact={f}
                limit={limits.text}
                busy={busy}
                onCorrect={(value) =>
                  change.mutateAsync({ id: f.id, patch: { text: value } }).then(
                    () => true,
                    () => false,
                  )
                }
                onShare={(shared) => void share(f, shared)}
                onDelete={() => void ask(f)}
              />
            ))}
          </ul>
        )}
        <p role="status" className="sr-only">
          {status}
        </p>
        {change.isError ? <Alert>{copy.CHANGE_FAILED}</Alert> : null}
        {remove.isError ? <Alert>{copy.DELETE_FAILED}</Alert> : null}
      </PageSection>

      {offers.length > 0 || sawOffers.current ? (
        <PageSection title="Noticed by Lumogis">
          <FactOffers offers={offers} limit={limits.text} showChat />
        </PageSection>
      ) : null}

      <PageSection title="Add a fact">
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (text.trim() !== "" && !tooLong && !add.isPending) add.mutate(text.trim());
          }}
        >
          <Label htmlFor="add-fact">One thing to remember</Label>
          <Input
            id="add-fact"
            value={text}
            onChange={(e) => {
              pendingId.current = null;
              setSaved(false);
              if (!add.isPending) add.reset();
              setText(e.target.value);
            }}
            placeholder="My shoe size is 42 wide."
            aria-invalid={tooLong}
          />
          <div>
            <Button type="submit" disabled={text.trim() === "" || tooLong || add.isPending}>
              Add
            </Button>
          </div>
        </form>
        {tooLong ? <Alert>{`Too long: keep it to ${limits.text} characters.`}</Alert> : null}
        {add.isError ? <Alert>{isTooMany(add.error) ? copy.tooManyFacts(limits.facts) : copy.ADD_FAILED}</Alert> : null}
        <p role="status" className="m-0 mt-2 text-sm text-muted-foreground">
          {saved ? use ? "Saved." : <NotUsedNote /> : ""}
        </p>
      </PageSection>

      <AboutYou stored={settings.data.about_you} limit={settings.data.limits.about_you} />
      <Switches data={settings.data} canNotice={canNotice} />
      {dialog}
    </section>
  );
}
