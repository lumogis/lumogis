// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → You → Speakers (LUM-1111): a member turns on personal answers at a speaker, tries it
// for two weeks and says of each entry whether it was them. Listed once an admin has linked them.

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  fetchMySpeakerIdentity,
  fetchMySpeakerLog,
  MY_SPEAKER_IDENTITY_KEY,
  MY_SPEAKER_LOG_KEY,
  openSpeakerTestWindow,
  putMySpeakerIdentity,
  restartMySpeakerTrial,
  reviewSpeakerLogRow,
  SPEAKER_LOG_PAGE,
  startMySpeakerAnswers,
  type SpeakerIdentity,
  type SpeakerIdentityPut,
  type SpeakerLogRow,
  type SpeakerLogVerdict,
} from "../../api/speakerIdentity";
import { useAuth } from "../../auth/AuthProvider";
import { ConfirmDialog } from "../../components/page/ConfirmDialog";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection, Row } from "../../components/page/PageSection";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Checkbox } from "../../components/ui/checkbox";
import { Label } from "../../components/ui/label";
import { Switch } from "../../components/ui/switch";
import { describeError, type DescribedError } from "../../copy/errors";
import { formatDateTime } from "../../util/formatTimestamp";
import { BLOCKERS, CODES, LIMITS, LOG_INTRO, reasonWords, TESTS, TRIAL_SAYS_NOTHING } from "./identityCopy";

const failure = (e: unknown, action: string): DescribedError => describeError(e, { action, codes: CODES });

export function MeSpeakersView(): JSX.Element {
  const { client } = useAuth();
  const q = useQuery({ queryKey: MY_SPEAKER_IDENTITY_KEY, queryFn: () => fetchMySpeakerIdentity(client) });
  if (q.isPending) {
    return (
      <LoadingPlaceholder label="Loading">
        <SkeletonText />
      </LoadingPlaceholder>
    );
  }
  if (q.isError) return <ErrorAlert error={failure(q.error, "load this page")} />;
  if (!q.data.linked) {
    return (
      <PageSection title="Your own answers at a speaker">
        <p className="m-0 text-sm text-muted-foreground">
          An admin has to link you to your phone and your voiceprint first, in the settings for Home Assistant.
        </p>
      </PageSection>
    );
  }
  return (
    <>
      <Switches me={q.data} />
      {q.data.enabled ? <Trial me={q.data} /> : null}
      <Log />
    </>
  );
}

/** One change to the member's settings. The buttons of a section share one error line. */
function useChange(
  action: string,
  setError: (e: DescribedError | null) => void,
  run: (body?: SpeakerIdentityPut) => Promise<SpeakerIdentity>,
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: run,
    onMutate: () => setError(null),
    onSuccess: (data) => qc.setQueryData(MY_SPEAKER_IDENTITY_KEY, data),
    onError: (e) => setError(failure(e, action)),
  });
}

function Switches({ me }: { me: SpeakerIdentity }): JSX.Element {
  const { client } = useAuth();
  const [error, setError] = useState<DescribedError | null>(null);
  const change = useChange("save that", setError, (body) => putMySpeakerIdentity(client, body!));
  const put = (part: Partial<SpeakerIdentityPut>) =>
    change.mutate({ enabled: me.enabled, notify: me.notify, confirm_voiceprint: false, owner_tests: {}, ...part });
  const needsConfirm = !me.voiceprint_confirmed || me.voiceprint_changed;
  return (
    <PageSection title="Your own answers at a speaker" description={LIMITS}>
      <dl className="m-0">
        <Row label="You in Home Assistant">{me.person_name ?? "Can't be read right now"}</Row>
        <Row label="Your phone">{me.phone_name ?? "Can't be read right now"}</Row>
        <Row label="Your voiceprint">{me.voiceprint_name ?? "Can't be read right now"}</Row>
      </dl>
      <div className="mt-3 flex flex-col gap-3">
        <ErrorAlert error={error} />
        {needsConfirm ? (
          <Alert>
            <AlertDescription className="flex flex-col items-start gap-2">
              {me.voiceprint_changed
                ? "Your voiceprint has changed since you confirmed it. If you taught it your voice again, confirm it. If you did not, tell an admin."
                : "Is this your phone, and does this voiceprint hold only your voice?"}
              <Button type="button" size="sm" disabled={change.isPending} onClick={() => put({ confirm_voiceprint: true })}>
                Yes, this is me
              </Button>
            </AlertDescription>
          </Alert>
        ) : null}
        <Label className="flex items-center gap-2 text-sm font-normal">
          <Switch
            checked={me.enabled}
            disabled={change.isPending || (!me.enabled && !me.voiceprint_confirmed)}
            onCheckedChange={(on) => put({ enabled: on })}
          />
          Let speakers answer my own questions
        </Label>
        <Label className="flex items-center gap-2 text-sm font-normal">
          <Switch checked={me.notify} disabled={change.isPending} onCheckedChange={(on) => put({ notify: on })} />
          Tell my phone when a speaker gave me a personal answer
        </Label>
      </div>
    </PageSection>
  );
}

function Trial({ me }: { me: SpeakerIdentity }): JSX.Element {
  const { client } = useAuth();
  const [error, setError] = useState<DescribedError | null>(null);
  const tick = useChange("save that", setError, (body) => putMySpeakerIdentity(client, body!));
  const start = useChange("start your answers", setError, () => startMySpeakerAnswers(client));
  const spoken = useChange("start the spoken test", setError, () => openSpeakerTestWindow(client, "live"));
  const recording = useChange("start the recording test", setError, () => openSpeakerTestWindow(client, "recording"));
  const restart = useChange("start again", setError, () => restartMySpeakerTrial(client));
  const [asking, setAsking] = useState(false);
  const busy = [tick, start, spoken, recording, restart].some((c) => c.isPending);
  const speaking = me.house_live && (me.live_since !== null || me.test_window === "live");
  // Tests 3 and 4 need the spoken test, so what stops that is left to do as well.
  const spokenTestsLeft = me.blockers.some((b) => b === "test_O5" || b === "test_O6");
  const left = [...new Set([...me.blockers, ...(spokenTestsLeft ? me.spoken_test_blockers : [])])];

  return (
    <PageSection title={me.live_since ? "Speaking your answers" : "Trying it out"} description={speaking ? undefined : TRIAL_SAYS_NOTHING}>
      <div className="flex flex-col gap-4" data-testid="speaker-trial">
        <ErrorAlert error={error} />
        {me.test_window ? (
          <p role="status" className="m-0 text-sm font-semibold">
            {me.test_window === "live" ? "The spoken test" : "The recording test"} runs until {formatDateTime(me.test_window_until)}.
          </p>
        ) : null}
        {me.live_since ? (
          <p className="m-0 text-sm">
            {me.house_live
              ? `Speakers answer your own questions since ${formatDateTime(me.live_since)}.`
              : `You are ready since ${formatDateTime(me.live_since)}. ${BLOCKERS.house_trial}`}
          </p>
        ) : (
          <>
            <p className="m-0 text-sm">Your two weeks began {formatDateTime(me.trial_started_at)}.</p>
            <ul className="m-0 flex list-none flex-col gap-3 p-0">
              {TESTS.map((t) => (
                <li key={t.id}>
                  <Label className="flex items-start gap-2 text-sm font-normal">
                    <Checkbox
                      checked={me.owner_tests[t.id] === true}
                      disabled={busy}
                      onCheckedChange={(on) =>
                        tick.mutate({
                          enabled: true, notify: me.notify, confirm_voiceprint: false, owner_tests: { [t.id]: on === true },
                        })
                      }
                    />
                    <span>
                      <span className="block font-semibold">{t.title}</span>
                      <span className="text-muted-foreground">{t.how}</span>
                    </span>
                  </Label>
                </li>
              ))}
            </ul>
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => recording.mutate(undefined)}>
                Start the recording test (30 minutes)
              </Button>
              <Button type="button" variant="outline" size="sm" disabled={busy || me.spoken_test_blockers.length > 0} onClick={() => spoken.mutate(undefined)}>
                Start the spoken test (15 minutes)
              </Button>
            </div>
            {left.length > 0 ? (
              <section aria-label="Left to do" className="text-sm">
                <h3 className="m-0 text-sm font-semibold">Left to do</h3>
                <ul className="mb-0 mt-1 list-disc pl-5">
                  {left.map((b) => (
                    <li key={b}>{BLOCKERS[b] ?? "Something is still missing."}</li>
                  ))}
                </ul>
              </section>
            ) : null}
            <div>
              <Button type="button" disabled={busy || me.blockers.length > 0} onClick={() => start.mutate(undefined)}>
                Start speaking my answers
              </Button>
            </div>
          </>
        )}
        <div>
          <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => setAsking(true)}>
            Start the two weeks again
          </Button>
        </div>
      </div>
      <ConfirmDialog
        open={asking}
        title="Start the two weeks again?"
        description="Speakers stop telling you personal things until the new two weeks and the four tests are done."
        confirmLabel="Start again"
        onConfirm={() => {
          setAsking(false);
          restart.mutate(undefined);
        }}
        onCancel={() => setAsking(false)}
      />
    </PageSection>
  );
}

function details(r: SpeakerLogRow): string {
  const parts: string[] = [];
  if (r.score !== null) parts.push(`voice ${r.score.toFixed(2)}${r.runner_up === null ? "" : `, next ${r.runner_up.toFixed(2)}`}`);
  if (r.phone_distance_m !== null) parts.push(`phone ${r.phone_distance_m.toFixed(1)} m away`);
  if (r.live) parts.push("answers were spoken");
  if (r.test_run) parts.push("recording test");
  return parts.join(" · ");
}

const VERDICTS: Record<SpeakerLogVerdict, string> = { me: "It was me", not_me: "It wasn't me", test: "A test" };

function Log(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [error, setError] = useState<DescribedError | null>(null);
  const [notMe, setNotMe] = useState<number | null>(null);
  const [changing, setChanging] = useState<number | null>(null);
  const q = useInfiniteQuery({
    queryKey: MY_SPEAKER_LOG_KEY,
    queryFn: ({ pageParam }) => fetchMySpeakerLog(client, pageParam),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => (last.length === SPEAKER_LOG_PAGE ? last[last.length - 1]!.id : undefined),
  });
  const review = useMutation({
    mutationFn: ({ id, verdict }: { id: number; verdict: SpeakerLogVerdict }) => reviewSpeakerLogRow(client, id, verdict),
    onSuccess: () => {
      setError(null);
      setChanging(null);
      // The log's key starts with the page's own, so this reads both again.
      void qc.invalidateQueries({ queryKey: MY_SPEAKER_IDENTITY_KEY });
    },
    onError: (e) => setError(failure(e, "save that")),
  });
  const rows = (q.data?.pages ?? []).flat();
  return (
    <PageSection title="When a speaker heard you" description={LOG_INTRO}>
      <ErrorAlert error={error ?? (q.isError ? failure(q.error, "load the list") : null)} />
      {q.isSuccess && rows.length === 0 ? <p className="m-0 text-sm text-muted-foreground">Nothing yet.</p> : null}
      <ul className="m-0 flex list-none flex-col p-0">
        {rows.map((r) => (
          <li key={r.id} className="flex flex-col gap-1 border-b py-2 text-sm last:border-b-0" data-testid="speaker-log-row">
            <span>
              <span className="font-semibold">{reasonWords(r.reason)}</span> · {r.speaker} · {formatDateTime(r.at)}
            </span>
            {details(r) ? <span className="text-xs text-muted-foreground">{details(r)}</span> : null}
            {r.review && changing !== r.id ? (
              <span className="flex items-center gap-2">
                <Badge variant="secondary">{VERDICTS[r.review]}</Badge>
                <Button type="button" variant="ghost" size="sm" onClick={() => setChanging(r.id)}>
                  Change
                </Button>
              </span>
            ) : (
              <span className="flex flex-wrap gap-2">
                {(r.test_run ? (["me", "not_me", "test"] as const) : (["me", "not_me"] as const)).map((v) => (
                  <Button
                    key={v}
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={review.isPending}
                    onClick={() => (v === "not_me" && r.decision === "identified" ? setNotMe(r.id) : review.mutate({ id: r.id, verdict: v }))}
                  >
                    {VERDICTS[v]}
                  </Button>
                ))}
              </span>
            )}
          </li>
        ))}
      </ul>
      {q.hasNextPage ? (
        <Button type="button" variant="outline" size="sm" className="mt-2" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>
          Show older
        </Button>
      ) : null}
      <ConfirmDialog
        open={notMe !== null}
        title="Was somebody else taken for you?"
        description="Your trial stops until you start it again. If speakers already spoke your answers, they stop for the whole household and the admins are told."
        confirmLabel="It wasn't me"
        onConfirm={() => {
          if (notMe !== null) review.mutate({ id: notMe, verdict: "not_me" });
          setNotMe(null);
        }}
        onCancel={() => setNotMe(null)}
      />
    </PageSection>
  );
}
