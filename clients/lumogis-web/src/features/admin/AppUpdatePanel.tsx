// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// In-app update (LUM-1088), inside the Software updates card of Settings → Health and
// backups: the release notes, then either Update now or the reason it can't run here,
// then the progress and the outcome of a run. The server decides every one of those
// (`GET /api/v1/admin/update`); this panel only shows the answer and polls the run.
//
// Release notes are rendered by AnswerText (no HTML is ever created from them). A manual
// step's text is a plain text node and its link goes through safeReleaseUrl: both come
// from a file the release publishes.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ReactNode } from "react";

import {
  APP_UPDATE_STATE_QUERY_KEY,
  appUpdateErrorBody,
  runIsActive,
  startAppUpdate,
  useAppUpdateRun,
  useAppUpdateState,
  type AppUpdateRun,
} from "../../api/adminAppUpdate";
import { ADMIN_UPDATE_STATUS_QUERY_KEY, displayVersion, safeReleaseUrl } from "../../api/adminUpdateStatus";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../components/ui/alert-dialog";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { describeError, type DescribedError } from "../../copy/errors";
import { AnswerText } from "../chat/AnswerText";
import {
  CONFIRM_TITLE,
  LOST_LINK,
  LOST_TOUCH,
  PROGRESS_STEPS,
  RECONNECTING,
  confirmText,
  phaseLabel,
  refusalCopy,
  runOutcome,
  startErrorCopy,
  stillStarting,
  type CopyLink,
  type UpdateMessage,
} from "./appUpdateCopy";

/** Notes longer than this many lines start collapsed behind "Show all". */
const NOTES_COLLAPSE_LINES = 12;
/** "Still starting…" appears after this long in the Checking step. */
const STILL_STARTING_AFTER_MS = 60_000;
const DEFAULT_HEALTH_MINUTES = 10;

function ExternalLink({ link }: { link: CopyLink }): JSX.Element | null {
  const href = safeReleaseUrl(link.href);
  if (!href) return null;
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className="text-accent-text underline underline-offset-2">
      {link.label}
    </a>
  );
}

function Message({ message }: { message: UpdateMessage }): JSX.Element {
  return (
    <div className="flex flex-col gap-1">
      <p className="m-0">{message.text}</p>
      {message.lines?.map((l) => (
        <p key={l} className="m-0">
          {l}
        </p>
      ))}
      {message.link ? (
        <p className="m-0">
          <ExternalLink link={message.link} />
        </p>
      ) : null}
    </div>
  );
}

function ReleaseNotes({
  markdown,
  truncated,
  releaseUrl,
  version,
}: {
  markdown: string;
  truncated: boolean;
  releaseUrl: string | null;
  version: string;
}): JSX.Element {
  const long = markdown.split("\n").length > NOTES_COLLAPSE_LINES;
  const [expanded, setExpanded] = useState(false);
  const collapsed = long && !expanded;
  return (
    <div data-testid="app-update-notes" className="flex flex-col gap-2">
      <h3 className="m-0 text-sm font-semibold">{`What's new in ${version}`}</h3>
      <div className={collapsed ? "max-h-56 overflow-hidden text-sm" : "text-sm"}>
        <AnswerText text={markdown} />
      </div>
      {long ? (
        <Button type="button" variant="link" size="sm" className="self-start px-0" onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show less" : "Show all"}
        </Button>
      ) : null}
      {truncated ? (
        <p className="m-0 text-sm text-muted-foreground">
          These notes are cut short.{" "}
          {releaseUrl ? <ExternalLink link={{ label: "Read the rest on the release page", href: releaseUrl }} /> : null}
        </p>
      ) : null}
    </div>
  );
}

function Progress({
  run,
  reconnecting,
  lost,
  checkingForMs,
}: {
  run: AppUpdateRun;
  reconnecting: boolean;
  lost: boolean;
  checkingForMs: number;
}): JSX.Element {
  const goingBack = run.phase === "rolling_back";
  const currentIndex = PROGRESS_STEPS.findIndex((s) => s.id === run.phase);
  const minutes = run.health_timeout_sec ? Math.ceil(run.health_timeout_sec / 60) : DEFAULT_HEALTH_MINUTES;
  return (
    <div data-testid="app-update-progress" className="flex flex-col gap-2" aria-live="polite">
      <p className="m-0 text-sm font-medium">
        {goingBack
          ? `${run.target_version} did not start. Going back…`
          : `Updating to ${run.target_version}. ${phaseLabel(run.phase)}…`}
      </p>
      <ol className="m-0 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-sm">
        {PROGRESS_STEPS.map((s, i) => {
          const done = goingBack || (currentIndex >= 0 && i < currentIndex);
          const current = !goingBack && i === currentIndex;
          return (
            <li
              key={s.id}
              aria-current={current ? "step" : undefined}
              className={current ? "font-semibold" : done ? "text-muted-foreground line-through" : "text-muted-foreground"}
            >
              {s.label}
            </li>
          );
        })}
        {goingBack ? (
          <li aria-current="step" className="font-semibold">
            Going back
          </li>
        ) : null}
      </ol>
      {run.phase === "checking" && checkingForMs >= STILL_STARTING_AFTER_MS ? (
        <p className="m-0 text-sm text-muted-foreground">{stillStarting(minutes)}</p>
      ) : null}
      {lost ? (
        <div className="flex flex-col gap-1 text-sm">
          <p className="m-0">{LOST_TOUCH}</p>
          <p className="m-0">
            <ExternalLink link={LOST_LINK} />
          </p>
          <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => window.location.reload()}>
            Reload
          </Button>
        </div>
      ) : reconnecting ? (
        <p className="m-0 text-sm text-muted-foreground">{RECONNECTING}</p>
      ) : null}
    </div>
  );
}

function Outcome({ run }: { run: AppUpdateRun }): JSX.Element | null {
  const outcome = runOutcome(run);
  if (!outcome) return null;
  const danger = outcome.tone === "danger" || outcome.tone === "warning";
  return (
    <Alert
      data-testid="app-update-outcome"
      variant={outcome.tone === "danger" ? "destructive" : "default"}
      role={danger ? "alert" : "status"}
    >
      <AlertDescription className="flex flex-col gap-1">
        <strong>{outcome.title}</strong>
        {outcome.lines.map((l) => (
          <span key={l}>{l}</span>
        ))}
        {outcome.link ? (
          <span>
            <ExternalLink link={outcome.link} />
          </span>
        ) : null}
        {outcome.reload ? (
          <span>
            <Button type="button" size="sm" onClick={() => window.location.reload()}>
              Reload
            </Button>
          </span>
        ) : null}
      </AlertDescription>
    </Alert>
  );
}

/** Re-renders every few seconds while `on`, so a time-based line appears even when polls return the same answer. */
function useTicking(on: boolean): void {
  const [, setTick] = useState(0);
  useEffect(() => {
    if (!on) return undefined;
    const id = setInterval(() => setTick((n) => n + 1), 5000);
    return () => clearInterval(id);
  }, [on]);
}

/** The run to show: the poll's answer, else the one in the state; a just-started run shows as "starting". */
function pickRun(
  polled: AppUpdateRun | null | undefined,
  fromState: AppUpdateRun | null | undefined,
  startedId: string | null,
  startedTarget: string,
): AppUpdateRun | null {
  const latest = polled ?? fromState ?? null;
  if (startedId !== null && latest?.run_id !== startedId) {
    return { run_id: startedId, phase: "starting", target_version: startedTarget, started_at: new Date().toISOString() };
  }
  return latest;
}

export function AppUpdatePanel({ fallback }: { fallback?: ReactNode }): JSX.Element | null {
  const { client } = useAuth();
  const isAdmin = useUser()?.role === "admin";
  const queryClient = useQueryClient();
  const state = useAppUpdateState();
  const [confirming, setConfirming] = useState(false);
  const [startedId, setStartedId] = useState<string | null>(null);
  const [startedTarget, setStartedTarget] = useState("");
  const [startMessage, setStartMessage] = useState<UpdateMessage | null>(null);
  const [startFailure, setStartFailure] = useState<DescribedError | null>(null);
  const [pollOn, setPollOn] = useState(false);
  const poll = useAppUpdateRun(pollOn);
  const checkingSince = useRef<number | null>(null);
  const refreshedFor = useRef<string | null>(null);

  const data = state.data;
  const run = pickRun(poll.run, data?.run, startedId, startedTarget);
  const active = runIsActive(run);
  useEffect(() => setPollOn(active), [active]);

  // One refresh per finished run: eligibility, and the corner / card version after a success.
  const finishedKey = run && run.result != null && !run.derived ? `${run.run_id}:${run.result}` : null;
  useEffect(() => {
    if (finishedKey === null || refreshedFor.current === finishedKey) return;
    refreshedFor.current = finishedKey;
    void queryClient.invalidateQueries({ queryKey: APP_UPDATE_STATE_QUERY_KEY, exact: true });
    if (run?.result === "succeeded") void queryClient.invalidateQueries({ queryKey: ADMIN_UPDATE_STATUS_QUERY_KEY });
  }, [finishedKey, queryClient, run?.result]);

  useTicking(run?.phase === "checking");
  if (run?.phase === "checking") {
    if (checkingSince.current === null) checkingSince.current = Date.now();
  } else {
    checkingSince.current = null;
  }

  const start = useMutation({
    mutationFn: (target: string) => startAppUpdate(client, target),
    onSuccess: (r, target) => {
      setStartMessage(null);
      setStartFailure(null);
      setStartedTarget(target);
      setStartedId(r.run_id);
    },
    onError: (e) => {
      const body = appUpdateErrorBody(e);
      if (body) {
        setStartFailure(null);
        setStartMessage(startErrorCopy(body));
      } else {
        setStartMessage(null);
        setStartFailure(describeError(e, { action: "start the update" }));
      }
      void queryClient.invalidateQueries({ queryKey: APP_UPDATE_STATE_QUERY_KEY, exact: true });
    },
  });

  if (!isAdmin) return null;

  const latest = data?.latest_version ? displayVersion(data.latest_version) : null;
  const current = data ? displayVersion(data.current_version) : "";
  const outcome = run && run.result != null ? runOutcome(run) : null;
  const showRun = run !== null && (active || run.result != null);
  // A Core-derived result (interrupted, launch_failed) keeps polling but already says what to do.
  const derivedOutcome = active && run !== null && run.derived === true && runOutcome(run) !== null;
  // A refusal that only repeats what the outcome already says (the household must act first).
  const refusal =
    data?.refusal && !(outcome?.needsAction && data.refusal.code === "previous_run_unresolved") ? data.refusal : null;
  // A Core-derived result keeps the page polling but does not block a new run (Core decides that).
  const running = run !== null && run.result == null && run.code !== "interrupted";
  const showUpdate = latest !== null && !running && (data?.can_update === true || refusal !== null);
  const checkingForMs = checkingSince.current === null ? 0 : Date.now() - checkingSince.current;

  if (!showRun && !showUpdate) return fallback ? <>{fallback}</> : null;

  const refusalMessage = refusal ? refusalCopy(refusal) : null;

  return (
    <div data-testid="app-update-panel" className="flex flex-col gap-3">
      {showRun && run ? (
        active && !derivedOutcome ? (
          <Progress run={run} reconnecting={poll.reconnecting} lost={poll.lost} checkingForMs={checkingForMs} />
        ) : (
          <Outcome run={run} />
        )
      ) : null}

      {showUpdate && latest ? (
        <>
          {data?.notes_markdown ? (
            <ReleaseNotes
              markdown={data.notes_markdown}
              truncated={data.notes_truncated === true}
              releaseUrl={data.release_url ?? null}
              version={latest}
            />
          ) : null}

          {refusal && refusalMessage ? (
            <Alert data-testid="app-update-refusal">
              <AlertDescription className="flex flex-col gap-2">
                <Message message={refusalMessage} />
                {refusal.code === "manual_steps" && refusal.manual_steps?.length ? (
                  <ul className="m-0 flex list-disc flex-col gap-1 pl-5">
                    {refusal.manual_steps.map((s) => {
                      const href = safeReleaseUrl(s.doc_url);
                      return (
                        <li key={s.id}>
                          {s.text}
                          {href ? (
                            <>
                              {" "}
                              <a
                                href={href}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="text-accent-text underline underline-offset-2"
                              >
                                Read more
                              </a>
                            </>
                          ) : null}
                        </li>
                      );
                    })}
                  </ul>
                ) : null}
              </AlertDescription>
            </Alert>
          ) : null}

          {startMessage ? (
            <Alert role="alert" variant="destructive">
              <AlertDescription>
                <Message message={startMessage} />
              </AlertDescription>
            </Alert>
          ) : null}
          <ErrorAlert error={startFailure} />

          {data?.can_update === true ? (
            <div>
              <Button type="button" disabled={start.isPending} onClick={() => setConfirming(true)}>
                Update now
              </Button>
            </div>
          ) : null}
        </>
      ) : null}

      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{CONFIRM_TITLE}</AlertDialogTitle>
            <AlertDialogDescription>{confirmText(latest ?? "", current)}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                setConfirming(false);
                if (latest) start.mutate(latest);
              }}
            >
              Update
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
