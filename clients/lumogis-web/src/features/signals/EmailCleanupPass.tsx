// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-646 — chunked inbox cleanup: pick a date range, watch Lumogis sort it, then choose
// per category what to label and what to file into folders. Nothing changes before Apply. A separate "empty spam to Trash"
// action operates on the provider's Junk folder. Every action is reversible (job-scoped
// undo). Move-to-Trash is confined to the spam folder — the window pass never trashes
// inbox mail.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useAuth } from "../../auth/AuthProvider";
import { ApiError } from "../../api/client";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { starvationWarning, type StarvationWarning } from "./externalConsumerWarning";
import {
  approveCleanup,
  FILED_AT_ONCE,
  getCleanupSpam,
  getEmailOrganize,
  getLatestCleanup,
  PEOPLE_CATEGORY,
  startCleanup,
  startCleanupSpam,
  undoCleanup,
  type CleanupJob,
  type CleanupProposal,
  type CleanupState,
} from "../../api/emailSources";
import { getLabelSuggestions } from "../../api/emailOwnWords";
import { getTaxonomy } from "../../api/meEmailLabels";
import { CleanupItems } from "./CleanupItems";
import { EmailFolders } from "./EmailFolders";

export interface EmailCleanupPassProps {
  sourceId: string;
  /** From the provider registry: does this provider display Lumogis labels? */
  labelVisible: boolean;
}

const TERMINAL: CleanupState[] = ["done", "failed"];

const POLL_MS = 5000;

function isOpen(job?: CleanupJob | null): job is CleanupJob {
  return !!job && !TERMINAL.includes(job.state);
}

interface Choice {
  label: boolean;
  move: boolean;
}

const changes = (n: number) => `${n} ${n === 1 ? "change" : "changes"}`;

/** What the job is doing, or how it ended, in words. */
function describeJob(job: CleanupJob): string {
  const spam = job.kind === "spam";
  switch (job.state) {
    case "pending":
    case "backfilling":
      return spam ? "Moving spam to Trash" : "Reading and sorting your mail";
    case "ready":
      return "Waiting for your choice";
    case "executing":
      return "Labelling and filing your mail";
    case "undoing":
      return "Undoing";
    default: {
      const back = job.reversed ?? 0;
      const left = job.unreversed ?? 0;
      if (job.state === "failed" && left > 0) {
        return `Partly undone: ${changes(back)} taken back, ${left} could not be put back`;
      }
      if (back > 0 && left === 0) return `Undone: ${changes(back)} taken back`;
      if (job.state === "failed") return "Stopped before it was finished";
      const done = job.counts
        ? job.counts.labeled + job.counts.executed
        : (job.spam_count ?? 0);
      return done > 0 ? "Finished" : "Finished: nothing was changed";
    }
  }
}

export function EmailCleanupPass({ sourceId, labelVisible }: EmailCleanupPassProps): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const [remember, setRemember] = useState(false);
  const [open, setOpen] = useState<string[]>([]);
  const [msg, setMsg] = useState<string | null>(null);
  const [starvation, setStarvation] = useState<StarvationWarning | null>(null);

  const onErr = (e: unknown) =>
    setMsg(e instanceof ApiError ? "Something went wrong. Try again." : "Failed");

  // The server knows the mailbox's job, so it is here again after leaving the page and
  // the same in every tab.
  const jobKey = ["email-cleanup", sourceId];
  const jobQ = useQuery({
    queryKey: jobKey,
    queryFn: () => getLatestCleanup(client, sourceId),
    refetchInterval: (q) => (isOpen(q.state.data?.job) ? POLL_MS : false),
  });
  const refreshJob = () => qc.invalidateQueries({ queryKey: jobKey });

  // Lazy: checking the spam folder opens an IMAP session, so only fetch when the user
  // asks — never eagerly on mount (this panel lives in a <details>, so it renders for
  // every mailbox on the email page).
  const spamQ = useQuery({
    queryKey: ["email-cleanup-spam", sourceId],
    queryFn: () => getCleanupSpam(client, sourceId),
    enabled: false,
  });
  // Emptying the folder, or undoing that, makes the number old: ask again.
  const forgetSpam = () => qc.resetQueries({ queryKey: ["email-cleanup-spam", sourceId] });

  const job = jobQ.data?.job;
  const jobId = job?.job_id;
  const jobActive = isOpen(job);

  // Ticks and a warning belong to one job's list.
  useEffect(() => {
    setChoices({});
    setRemember(false);
    setOpen([]);
    setStarvation(null);
  }, [jobId]);

  const onJobErr = (e: unknown) => {
    void refreshJob();
    if (e instanceof ApiError && e.code === "cleanup_active") {
      setMsg("A clean-up is already open for this mailbox. It is shown here.");
    } else if (e instanceof ApiError && e.code === "job_not_ready") {
      setMsg("This clean-up has changed since. Its current state is shown here.");
    } else {
      onErr(e);
    }
  };

  const startM = useMutation({
    mutationFn: () =>
      startCleanup(client, sourceId, {
        window_start: start || null,
        window_end: end || null,
      }),
    onSuccess: () => {
      setMsg(null);
      return refreshJob();
    },
    onError: onJobErr,
  });

  const proposals = useMemo(() => job?.proposals ?? [], [job?.proposals]);
  const actions = proposals
    .map((p) => ({
      category: p.category,
      label: p.can_label && !!choices[p.category]?.label,
      move: p.can_move && !!choices[p.category]?.move,
    }))
    .filter((a) => a.label || a.move);
  // Unticking the last action takes the new-mail box with it, so it can't come back by itself.
  const nothingTicked = actions.length === 0;
  useEffect(() => {
    if (nothingTicked) setRemember(false);
  }, [nothingTicked]);
  // "Organize my mailbox" shows what new mail gets, which Apply and Undo can change.
  const refreshOrganize = () => qc.invalidateQueries({ queryKey: ["email-organize", sourceId] });

  const approveM = useMutation({
    // LUM-729: this is the second way to move mail out of INBOX, and it 422s the
    // same way the organize route does when paperless is configured. Without
    // this branch the user would meet "Something went wrong — try again" on a
    // refusal that trying again can never clear.
    mutationFn: ({ close, acknowledged }: { close?: boolean; acknowledged?: boolean }) =>
      approveCleanup(
        client,
        sourceId,
        jobId as string,
        close ? [] : actions,
        !close && remember && actions.length > 0,
        acknowledged,
      ),
    // The line that describes the job says what happens next.
    onSuccess: () => {
      setStarvation(null);
      setMsg(null);
      void refreshOrganize();
      return refreshJob();
    },
    onError: (e: unknown) => {
      const warn = starvationWarning(e);
      if (warn) {
        setStarvation(warn);
        setMsg(null);
        return;
      }
      onJobErr(e);
    },
  });

  const undoM = useMutation({
    mutationFn: () => undoCleanup(client, sourceId, jobId as string),
    onSuccess: () => {
      setMsg(null);
      void refreshOrganize();
      void forgetSpam();
      return refreshJob();
    },
    onError: onJobErr,
  });

  const spamM = useMutation({
    mutationFn: () => startCleanupSpam(client, sourceId),
    onSuccess: () => {
      setMsg(null);
      void forgetSpam();
      return refreshJob();
    },
    onError: onJobErr,
  });

  const progressPct = Math.round((job?.progress ?? 0) * 100);
  const finished = !!job && TERMINAL.includes(job.state);
  const undone = (job?.reversed ?? 0) > 0;
  const notChanged = job?.not_changed ?? 0;
  // The standing choices can be switched off again, so ask what is on now.
  const organizeQ = useQuery({
    queryKey: ["email-organize", sourceId],
    queryFn: () => getEmailOrganize(client, sourceId),
    enabled: !!job?.remember && finished,
  });
  const stillSorting = !!(organizeQ.data?.organize_label || organizeQ.data?.organize_folder);

  // An acknowledgement is of a specific set of choices; changing them invalidates it
  // (LUM-729).
  const choose = (slug: string, op: keyof Choice, on: boolean) => {
    setStarvation(null);
    setChoices((cur) => ({
      ...cur,
      [slug]: { ...{ label: false, move: false }, ...cur[slug], [op]: on },
    }));
  };

  const toggleOpen = (slug: string) =>
    setOpen((cur) => (cur.includes(slug) ? cur.filter((s) => s !== slug) : [...cur, slug]));

  const suggestQ = useQuery({
    queryKey: ["email-labels", "suggestions"],
    queryFn: () => getLabelSuggestions(client),
    enabled: job?.kind === "window" && job.state === "ready",
    retry: false,
  });
  const suggested = suggestQ.data?.suggestions?.length ?? 0;

  // The lines of one category together, in the order the categories have everywhere.
  const taxQ = useQuery({
    queryKey: ["email-labels", "taxonomy"],
    queryFn: () => getTaxonomy(client),
  });
  const topOf = (p: CleanupProposal) => p.top_category || p.category;
  const groups = useMemo(() => {
    const order = (slug: string) => taxQ.data?.categories.findIndex((c) => c.slug === slug) ?? 0;
    const found = new Map<string, CleanupProposal[]>();
    for (const p of proposals) {
      const top = p.top_category || p.category;
      found.set(top, [...(found.get(top) ?? []), p]);
    }
    return [...found.entries()].sort((a, b) => order(a[0]) - order(b[0]));
  }, [proposals, taxQ.data]);
  // Approved moves that new mail only gets once it is marked Done.
  const waitForDone = [
    ...new Set(
      proposals
        .filter((p) => !FILED_AT_ONCE.has(topOf(p)) && actions.some((a) => a.move && a.category === p.category))
        .map((p) => p.top_category_label || p.label || p.category),
    ),
  ];

  const line = (p: CleanupProposal, grouped: boolean) => {
    const name = p.label ?? p.category;
    const shown = open.includes(p.category);
    return (
      <li key={p.category} data-category={p.category} className="grid gap-2">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <span className="min-w-0 flex-1 text-sm">
            {grouped && p.category === topOf(p) ? "Without a label" : name} ({p.count})
          </span>
          {p.can_label && (
            <Label>
              <Checkbox
                aria-label={`Label: ${name}`}
                checked={!!choices[p.category]?.label}
                onCheckedChange={(on: boolean) => choose(p.category, "label", on)}
              />
              Label
            </Label>
          )}
          {p.can_move && (
            <Label>
              <Checkbox
                aria-label={`Move to folder: ${name}`}
                checked={!!choices[p.category]?.move}
                onCheckedChange={(on: boolean) => choose(p.category, "move", on)}
              />
              Move to folder
            </Label>
          )}
          {!p.can_move && topOf(p) === PEOPLE_CATEGORY && p.category !== "other" && (
            <span className="text-sm text-muted-foreground">stays in your inbox</span>
          )}
          <Button
            type="button"
            variant="ghost"
            aria-expanded={shown}
            onClick={() => toggleOpen(p.category)}
          >
            {shown ? "Hide mails" : "Show mails"}
          </Button>
        </div>
        {p.category === "other" && (
          <p className="m-0 text-sm text-muted-foreground">
            Lumogis leaves these where they are.
          </p>
        )}
        {shown && job && (
          <CleanupItems sourceId={sourceId} jobId={job.job_id} category={p.category} name={name} />
        )}
      </li>
    );
  };

  return (
    <section aria-labelledby="cleanup-heading" data-testid="email-cleanup-pass" className="grid gap-4">
      <div>
        <h3 id="cleanup-heading" className="m-0 text-sm font-semibold">
          Clean up my inbox
        </h3>
        <p className="m-0 mt-1 text-sm text-muted-foreground">
          Work through a messy inbox one date range at a time. Lumogis sorts the mail and shows
          you what it would do. Nothing in your mailbox changes until you choose Apply, and
          everything can be undone.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <div className="grid gap-1.5">
          <Label>
            From
            <Input
              type="date"
              aria-label="Start date"
              value={start}
              onChange={(e) => setStart(e.target.value)}
            />
          </Label>
        </div>
        <div className="grid gap-1.5">
          <Label>
            To
            <Input
              type="date"
              aria-label="End date"
              value={end}
              onChange={(e) => setEnd(e.target.value)}
            />
          </Label>
        </div>
        <Button
          type="button"
          variant="outline"
          onClick={() => startM.mutate()}
          disabled={startM.isPending || jobActive}
        >
          Start cleanup
        </Button>
      </div>

      {job && (
        <div data-testid="cleanup-progress" className="grid gap-1 text-sm">
          {jobActive && job.state !== "undoing" && (
            <progress
              value={progressPct}
              max={100}
              aria-label="Clean-up progress"
              className="h-2 w-full max-w-sm"
            />
          )}
          <span role="status">
            {describeJob(job)}
            {job.counts && (
              <span data-testid="cleanup-counts">
                {" "}
                · {job.counts.classified} classified, {job.counts.labeled} labelled,{" "}
                {job.counts.executed} filed
              </span>
            )}
          </span>
          {notChanged > 0 && !undone && (
            <span>
              {notChanged} {notChanged === 1 ? "mail" : "mails"} could not be changed.
            </span>
          )}
          {job.remember && finished && stillSorting && (
            <span className="text-muted-foreground">
              {undone
                ? "New mail is still sorted this way until you switch it off under Organize my mailbox."
                : "New mail is sorted the same way. You can change this under Organize my mailbox."}
            </span>
          )}
          {jobActive && (
            <span className="text-muted-foreground">
              You can leave this page.
              {job.state === "ready"
                ? " This list stays until you choose or undo."
                : " Lumogis works on it at each mail check; Sync now does the next part right away."}
            </span>
          )}
        </div>
      )}

      {!!job?.folders_waiting && <EmailFolders sourceId={sourceId} show="questions" />}

      {job?.kind === "window" && job.state === "ready" && (
        <fieldset data-testid="cleanup-proposals" className="m-0 grid gap-2 rounded-lg border p-3">
          <legend className="px-1 text-sm font-medium">
            {proposals.length > 0
              ? "What Lumogis would do"
              : "Lumogis found no mail to sort in this date range"}
          </legend>
          {suggested > 0 && (
            <p className="m-0 text-sm">
              <a href="#labels" className="text-accent-text underline underline-offset-2">
                Lumogis suggests {suggested} new {suggested === 1 ? "label" : "labels"}
              </a>
            </p>
          )}
          {!labelVisible && proposals.length > 0 && (
            <p role="note" data-testid="cleanup-label-caveat" className="m-0 text-sm text-muted-foreground">
              Your provider may not show Lumogis labels in its own app. Filing into folders
              makes the organization visible.
            </p>
          )}
          <ul role="list" className="m-0 grid list-none gap-3 p-0">
            {groups.map(([top, lines]) =>
              lines.length === 1 && lines[0].category === top ? (
                line(lines[0], false)
              ) : (
                <li key={top} data-group={top} className="grid gap-2">
                  <span className="text-sm font-semibold">
                    {lines[0].top_category_label ?? top}
                  </span>
                  <ul role="list" className="m-0 grid list-none gap-3 border-l-2 pl-3">
                    {lines.map((p) => line(p, true))}
                  </ul>
                </li>
              ),
            )}
          </ul>
          <Label className="items-start">
            <Checkbox
              checked={remember && actions.length > 0}
              disabled={actions.length === 0}
              onCheckedChange={(on: boolean) => {
                setStarvation(null);
                setRemember(on);
              }}
            />
            Do the same with new mail from now on
          </Label>
          {waitForDone.length > 0 && (
            <p className="m-0 text-sm text-muted-foreground">
              {waitForDone.join(" and ")} mail is filed when you mark it Done.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              onClick={() => approveM.mutate({})}
              disabled={approveM.isPending || actions.length === 0}
            >
              Apply
            </Button>
            <Button
              type="button"
              variant="outline"
              onClick={() => approveM.mutate({ close: true })}
              disabled={approveM.isPending}
            >
              Close without changes
            </Button>
          </div>
          {starvation && (
            <Alert data-testid="cleanup-starvation-warning" aria-labelledby="cleanup-starve-heading">
              <AlertTitle id="cleanup-starve-heading">This will hide mail from paperless</AlertTitle>
              <AlertDescription className="grid gap-2">
                <p className="m-0">{starvation.message}</p>
                <p className="m-0">{starvation.recovery}</p>
                {remember && <p className="m-0">This also counts for new mail from now on.</p>}
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    data-testid="cleanup-starvation-continue"
                    onClick={() => approveM.mutate({ acknowledged: true })}
                    disabled={approveM.isPending}
                  >
                    I understand, file them anyway
                  </Button>
                  <Button type="button" variant="ghost" onClick={() => setStarvation(null)}>
                    Cancel
                  </Button>
                </div>
              </AlertDescription>
            </Alert>
          )}
        </fieldset>
      )}

      {job?.undoable && (
        <div>
          <Button
            type="button"
            variant="outline"
            onClick={() => undoM.mutate()}
            disabled={undoM.isPending}
          >
            Undo this cleanup
          </Button>
        </div>
      )}

      <div data-testid="cleanup-spam" className="grid gap-2 text-sm">
        {!spamQ.data && (
          <div>
            <Button
              type="button"
              variant="outline"
              onClick={() => void spamQ.refetch()}
              // While the folder is being emptied or refilled, the number would be old at once.
              disabled={spamQ.isFetching || (jobActive && job?.kind === "spam")}
            >
              Check spam folder
            </Button>
          </div>
        )}
        {spamQ.data && !spamQ.data.trash_available && (
          <p role="note" className="m-0 text-muted-foreground">
            Your provider doesn’t expose a Trash folder, so spam clearing isn’t available here.
          </p>
        )}
        {spamQ.data?.trash_available && (
          <>
            <p className="m-0">
              Spam folder: {spamQ.data.spam_count} message
              {spamQ.data.spam_count === 1 ? "" : "s"}. Emptying it can be undone until your
              provider clears Trash.
            </p>
            <div>
              <Button
                type="button"
                variant="outline"
                onClick={() => spamM.mutate()}
                disabled={spamM.isPending || jobActive}
                title={jobActive ? "Finish the current cleanup first" : undefined}
              >
                Empty spam folder → Trash
              </Button>
            </div>
          </>
        )}
      </div>

      {msg && (
        <p role="status" className="m-0 text-sm text-muted-foreground">
          {msg}
        </p>
      )}
    </section>
  );
}
