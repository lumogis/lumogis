// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — `/email/sorted`: every step of the last 30 days, also what ran without
// asking, each with Undo.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";

import { useConfirm } from "@/components/page/ConfirmDialog";
import { EmptyState } from "@/components/page/EmptyState";
import { ErrorState } from "@/components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { PageHeader } from "@/components/page/PageHeader";
import { Button } from "@/components/ui/button";

import { ApiError } from "../../api/client";
import { fetchCandidates } from "../../api/emailAttachmentIngest";
import {
  dismissStep,
  getRecentlySorted,
  makeMoveRule,
  moveFailure,
  undoStep,
  type RecentEntry,
  type UndoStepResult,
} from "../../api/emailMoves";
import { undoCleanup } from "../../api/emailSources";
import { getTaxonomy } from "../../api/meEmailLabels";
import { useAuth } from "../../auth/AuthProvider";
import { pageDocs } from "../../copy/helpDocs";
import { help } from "../../copy/help";
import { formatDateTime } from "../../util/formatTimestamp";
import { EmailTabs } from "./EmailTabs";
import { count, futureMailSentence, keptSentence, mails } from "./moveWords";
import { RuleQuestion } from "./RuleQuestion";

const RECENT_KEY = ["email", "moves", "recent"];

const POLL_MS = 5000;
// A mailbox that can't be reached keeps a step open for long; stop asking then.
const POLL_FOR_MS = 3 * 60 * 1000;

function day(iso: string, month: boolean, year: boolean): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-GB", {
    day: "numeric",
    ...(month ? { month: "long" } : {}),
    ...(year ? { year: "numeric" } : {}),
    timeZone: "UTC",
  });
}

/** "1 to 20 December"; years only when the dates aren't both in this one. */
function windowWords(window: RecentEntry["window"]): string {
  const { start = null, end = null } = window ?? {};
  const thisYear = String(new Date().getFullYear());
  const year = [start, end].some((d) => d && !d.startsWith(thisYear));
  if (start && end) {
    const sameMonth = start.slice(0, 7) === end.slice(0, 7);
    return `of ${day(start, !sameMonth, year && !sameMonth)} to ${day(end, true, year)}`;
  }
  if (start) return `of mail since ${day(start, true, year)}`;
  if (end) return `of mail up to ${day(end, true, year)}`;
  return "of all mail";
}

function sentence(e: RecentEntry, place: string): string {
  const from = e.sender ? ` from ${e.sender}` : "";
  const some = e.mails === 1 ? "a mail" : mails(e.mails);
  switch (e.kind) {
    case "cleanup":
      return `Clean-up ${windowWords(e.window)}: ${mails(e.mails)} · you approved this`;
    case "older":
      return `${count(e.mails, "older mail")}${from} to ${place} · you approved this`;
    case "auto":
      return `${mails(e.mails)} to ${place} · without asking`;
    case "app":
      return `You moved ${some}${from} to ${place} in your mail app.`;
    default:
      return `You moved ${some}${from} to ${place}`;
  }
}

/** What a rule made from a step does from now on. */
function ruleWords(rule: RecentEntry["rule"], nameOf: (slug: string) => string): string | null {
  if (!rule?.enabled) return null;
  const sender = rule.match.sender?.[0];
  const domain = rule.match.sender_domain?.[0];
  const from = sender ?? (domain ? `everyone at ${domain}` : null);
  return from ? futureMailSentence(from, nameOf(rule.category)) : null;
}

/** Where the step stands, one line per thing there is to say. */
function states(e: RecentEntry): string[] {
  if (e.state === "undone") {
    return e.left > 0 ? [`Undone, but ${mails(e.left)} could not be put back.`] : ["Undone"];
  }
  const out: string[] = [];
  if (e.kind === "cleanup") {
    if (e.state === "open") out.push("Still being applied");
    if (e.state === "undoing") out.push("Being undone");
    return out;
  }
  if (e.state === "undoing") out.push("Being undone");
  if (e.state !== "done" && e.waiting === 0) out.push("Your mailbox follows at the next check");
  if (e.left > 0) out.push(`${e.left} could not be changed completely`);
  return out;
}

function Entry({
  entry,
  nameOf,
  onChanged,
}: {
  entry: RecentEntry;
  nameOf: (slug: string) => string;
  onChanged: () => void;
}): JSX.Element {
  const { client } = useAuth();
  const { confirm, dialog } = useConfirm();
  const [shown, setShown] = useState(false);
  const [result, setResult] = useState<UndoStepResult | null>(null);
  const text = sentence(entry, entry.to ? nameOf(entry.to) : "");

  const undoM = useMutation({
    mutationFn: async (): Promise<UndoStepResult | null> => {
      if (entry.kind !== "cleanup") return undoStep(client, entry.id as number);
      await undoCleanup(client, entry.source_id, entry.job_id as string);
      return null;
    },
    onSuccess: setResult,
    onSettled: onChanged,
  });
  const alwaysM = useMutation({
    mutationFn: () => makeMoveRule(client, entry.id as number, "sender"),
    onSettled: onChanged,
  });
  const noM = useMutation({
    mutationFn: () => dismissStep(client, entry.id as number),
    onSettled: onChanged,
  });

  const undo = async () => {
    if (
      entry.kind === "cleanup" &&
      !(await confirm({
        title: "Undo this clean-up?",
        description: "Everything it filed comes back to your inbox, also mail you have moved since.",
        confirmLabel: "Undo",
        destructive: false,
      }))
    ) {
      return;
    }
    undoM.mutate();
  };

  // What was noticed in the mail app changed nothing in the mailbox: nothing to undo.
  const undoable = entry.kind !== "app" && (entry.state === "open" || entry.state === "done");
  const already = undoM.error instanceof ApiError && undoM.error.code === "already_undone";
  const failed = (already ? null : undoM.error) ?? alwaysM.error ?? noM.error;
  // The step then stays as it was, and Undo stays too.
  const nothing = result?.undone === 0;
  // An older step carries the rule of the move it belongs to: said once, there.
  const rule = entry.kind === "older" ? null : ruleWords(entry.rule, nameOf);

  return (
    <li className="flex list-none flex-col gap-2 rounded-lg border bg-card p-3 text-sm text-card-foreground">
      <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
        <span className="min-w-0 flex-1 basis-60 break-words">{text}</span>
        <time className="text-xs text-muted-foreground" dateTime={entry.created_at}>
          {formatDateTime(entry.created_at)}
        </time>
      </div>
      {(nothing ? [] : states(entry)).map((line) => (
        <p key={line} className="m-0 text-muted-foreground">
          {line}
        </p>
      ))}
      {rule ? <p className="m-0 text-muted-foreground">{rule}</p> : null}
      {entry.kind === "auto" && undoable ? (
        <p className="m-0 text-muted-foreground">
          {entry.mails === 1
            ? "Undo puts the mail back in your inbox. It keeps its category."
            : "Undo puts the mails back in your inbox. They keep their category."}
        </p>
      ) : null}
      {entry.waiting > 0 && entry.state !== "undone" ? (
        <p className="m-0 text-muted-foreground">
          {entry.waiting === 1 ? "1 mail waits" : `${entry.waiting} mails wait`} for your answer
          about a folder.{" "}
          <Link to="/settings/email" className="text-accent-text underline underline-offset-2">
            Answer it in the mailbox settings
          </Link>
        </p>
      ) : null}
      {entry.kind === "app" && entry.ask && entry.sender ? (
        <div className="flex flex-wrap items-center gap-2">
          <span>Always do this for this sender?</span>
          <Button
            type="button"
            size="sm"
            disabled={alwaysM.isPending || noM.isPending}
            onClick={() => alwaysM.mutate()}
          >
            Always
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={alwaysM.isPending || noM.isPending}
            onClick={() => noM.mutate()}
          >
            No
          </Button>
        </div>
      ) : null}
      <div className="flex flex-wrap gap-2 empty:hidden">
        {entry.titles.length > 0 ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-expanded={shown}
            aria-label={`${shown ? "Hide" : "Show"} mails: ${text}`}
            onClick={() => setShown((v) => !v)}
          >
            {shown ? "Hide" : "Show"}
          </Button>
        ) : null}
        {undoable ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-label={`Undo: ${text}`}
            disabled={undoM.isPending}
            onClick={() => void undo()}
          >
            Undo
          </Button>
        ) : null}
      </div>
      {shown ? (
        <ul className="m-0 flex list-none flex-col gap-1 border-l-2 pl-3">
          {entry.titles.map((title, i) => (
            <li key={i} className="break-words">
              {title}
            </li>
          ))}
          {entry.mails > entry.titles.length ? (
            <li className="text-muted-foreground">and {entry.mails - entry.titles.length} more</li>
          ) : null}
        </ul>
      ) : null}
      {nothing ? (
        <p className="m-0" role="status">
          {result.kept > 0
            ? "Nothing was undone."
            : "Nothing was undone. There was nothing left to put back."}
        </p>
      ) : null}
      {result && result.kept > 0 ? (
        <p className="m-0" role="status">
          {keptSentence(result.kept)}
        </p>
      ) : null}
      {result?.rules.map((r) => (
        <RuleQuestion key={r.rule_id} rule={r} name={nameOf(r.category)} onChanged={onChanged} />
      ))}
      {failed ? (
        <p className="m-0 text-destructive" role="alert">
          {moveFailure(failed, "That didn't work. Try again.")}
        </p>
      ) : null}
      {dialog}
    </li>
  );
}

export function RecentlySortedPage(): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const pollSince = useRef<number | null>(null);
  const recentQ = useQuery({
    queryKey: RECENT_KEY,
    queryFn: () => getRecentlySorted(client),
    refetchInterval: (query) => {
      const busy = query.state.data?.steps.some((e) => e.state === "open" || e.state === "undoing");
      if (!busy) {
        pollSince.current = null;
        return false;
      }
      pollSince.current ??= Date.now();
      return Date.now() - pollSince.current < POLL_FOR_MS ? POLL_MS : false;
    },
  });
  const taxonomyQ = useQuery({
    queryKey: ["email-labels", "taxonomy"],
    queryFn: () => getTaxonomy(client),
  });
  const pendingQ = useQuery({
    queryKey: ["email", "attachment-candidates", "count"],
    queryFn: () => fetchCandidates(client, { limit: 1 }),
  });
  const nameOf = (slug: string) =>
    taxonomyQ.data?.categories.find((c) => c.slug === slug)?.label ?? "another category";
  const onChanged = () => {
    pollSince.current = null;
    void queryClient.invalidateQueries({ queryKey: ["email-labels", "rules"] });
    void queryClient.invalidateQueries({ queryKey: RECENT_KEY });
    void queryClient.invalidateQueries({ queryKey: ["email", "signals"] });
    void queryClient.invalidateQueries({ queryKey: ["email-cleanup"] });
  };
  const steps = recentQ.data?.steps ?? [];

  return (
    <section data-testid="recently-sorted" className="flex flex-col gap-3">
      <PageHeader
        title="Email"
        info={help.emailSorted.about}
        docs={pageDocs("emailSorted")}
        description="What was sorted in the last 30 days."
      />
      <EmailTabs active="sorted" pendingCount={pendingQ.data?.pending_total ?? 0} />
      {recentQ.isPending || taxonomyQ.isPending ? (
        <LoadingPlaceholder label="Loading what was sorted…">
          <SkeletonText lines={5} />
        </LoadingPlaceholder>
      ) : recentQ.isError ? (
        <ErrorState
          title="Couldn't load the list"
          message="Check your connection and try again."
          retryLabel="Retry"
          onRetry={() => void recentQ.refetch()}
        />
      ) : steps.length === 0 ? (
        <EmptyState title="Nothing sorted in the last 30 days." />
      ) : (
        <ul role="list" className="m-0 flex list-none flex-col gap-2 p-0">
          {steps.map((e) => (
            <Entry key={e.id ?? e.job_id} entry={e} nameOf={nameOf} onChanged={onChanged} />
          ))}
        </ul>
      )}
    </section>
  );
}
