// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Speakers part of Settings → Apps → Home Assistant (LUM-907, narrowed by LUM-1120): speaker
// tokens, whether speakers may operate devices without asking, the admin's own always-off-limits
// list, and the speakers Lumogis has heard (a speaker has a name and nothing else to set). Shown
// once Home Assistant is set up. Core computes what the page says about the model, sign-in and
// rooms; the page only shows it.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type JSX } from "react";

import {
  fetchSpeakers,
  fetchSpeakerSettings,
  fetchSpeakerTokens,
  mintSpeakerToken,
  putSpeaker,
  putSpeakerSettings,
  revokeSpeakerToken,
  SPEAKER_SETTINGS_KEY,
  SPEAKER_TOKENS_KEY,
  SPEAKERS_KEY,
  type SpeakerPublic,
} from "../../api/speaker";
import type { HousePublic } from "../../api/house";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { PageSection } from "../../components/page/PageSection";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { Switch } from "../../components/ui/switch";
import { Textarea } from "../../components/ui/textarea";
import { notifyDone } from "@/copy/feedback";
import { describeError, type DescribedError } from "../../copy/errors";
import { formatDateTime } from "../../util/formatTimestamp";
import {
  ADMIN_INTRO,
  ADMIN_TITLE,
  NEEDS_MODEL,
  NEEDS_SIGN_IN,
  NEEDS_TOOLS,
  NO_WORKING_TOKEN,
  LOCAL_COMMANDS_NOTE,
  OFF_LIMITS_HELP,
  OPERATE_ASK,
  OPERATE_DO,
  REPAIRS_NOTE,
  ROOMS,
  TOKEN_ONCE,
} from "../speaker/speakerCopy";
import { AdminSpeakerIdentity } from "./AdminSpeakerIdentity";

const CODES = {
  sign_in_required: NEEDS_SIGN_IN,
  too_many_tokens: "There are five speaker tokens already. Remove one first.",
} as const;

function failure(e: unknown, action: string): DescribedError {
  return describeError(e, { action, codes: CODES });
}

function SpeakerRow({ speaker }: { speaker: SpeakerPublic }): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [label, setLabel] = useState(speaker.label);
  const [error, setError] = useState<DescribedError | null>(null);
  const save = useMutation({
    mutationFn: () => putSpeaker(client, speaker.satellite_id, { label: label.trim() }),
    onSuccess: () => {
      setError(null);
      notifyDone("Saved.");
      void qc.invalidateQueries({ queryKey: SPEAKERS_KEY });
    },
    onError: (e) => setError(failure(e, "save this speaker")),
  });
  return (
    <li className="flex flex-col gap-2 rounded-md border border-border p-3" data-testid="speaker-row">
      <p className="m-0 text-sm font-semibold">{speaker.area_id ? `${speaker.satellite_id} · ${speaker.area_id}` : speaker.satellite_id}</p>
      <p className="m-0 text-xs text-muted-foreground">Last heard {formatDateTime(speaker.last_seen)}.</p>
      <Label className="text-sm">
        Name
        <Input value={label} maxLength={40} onChange={(e) => setLabel(e.target.value)} />
      </Label>
      <ErrorAlert error={error} />
      <div>
        <Button type="button" size="sm" disabled={save.isPending} onClick={() => save.mutate()}>
          Save this speaker
        </Button>
      </div>
    </li>
  );
}

export function AdminSpeakersSection({ house }: { house: HousePublic }): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const tokens = useQuery({ queryKey: SPEAKER_TOKENS_KEY, queryFn: () => fetchSpeakerTokens(client) });
  const settings = useQuery({ queryKey: SPEAKER_SETTINGS_KEY, queryFn: () => fetchSpeakerSettings(client) });
  const speakers = useQuery({ queryKey: SPEAKERS_KEY, queryFn: () => fetchSpeakers(client) });
  const [label, setLabel] = useState("");
  const [minted, setMinted] = useState<string | null>(null);
  const [ask, setAsk] = useState(false);
  const [offLimits, setOffLimits] = useState("");
  const [error, setError] = useState<DescribedError | null>(null);

  useEffect(() => {
    if (!settings.data) return;
    setAsk(settings.data.operate_mode === "ASK");
    setOffLimits(settings.data.off_limits_entities.join("\n"));
  }, [settings.data]);

  const mint = useMutation({
    mutationFn: () => mintSpeakerToken(client, label.trim()),
    onSuccess: (t) => {
      setError(null);
      setMinted(t.token);
      setLabel("");
      void qc.invalidateQueries({ queryKey: SPEAKER_TOKENS_KEY });
    },
    onError: (e) => setError(failure(e, "make a speaker token")),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => revokeSpeakerToken(client, id),
    onSuccess: () => {
      setError(null);
      void qc.invalidateQueries({ queryKey: SPEAKER_TOKENS_KEY });
    },
    onError: (e) => setError(failure(e, "remove that token")),
  });
  const save = useMutation({
    mutationFn: () =>
      putSpeakerSettings(client, {
        operate_mode: ask ? "ASK" : "DO",
        off_limits_entities: offLimits
          .split("\n")
          .map((l) => l.trim())
          .filter((l) => l !== ""),
      }),
    onSuccess: (data) => {
      setError(null);
      qc.setQueryData(SPEAKER_SETTINGS_KEY, data);
      notifyDone("Saved.");
    },
    onError: (e) => setError(failure(e, "save the speaker settings")),
  });

  return (
    <PageSection title={ADMIN_TITLE} description={ADMIN_INTRO}>
      <div className="flex flex-col gap-4" data-testid="admin-speakers">
        {house.speakers_need_sign_in ? (
          <Alert>
            <AlertDescription>{NEEDS_SIGN_IN}</AlertDescription>
          </Alert>
        ) : null}
        {house.speakers_model_reason === "no_local_model" ? (
          <Alert>
            <AlertDescription>{NEEDS_MODEL}</AlertDescription>
          </Alert>
        ) : null}
        {house.speakers_model_reason === "no_tool_support" ? (
          <Alert>
            <AlertDescription>{NEEDS_TOOLS}</AlertDescription>
          </Alert>
        ) : null}
        {tokens.isSuccess && tokens.data.length === 0 && (speakers.data ?? []).length > 0 ? (
          <Alert>
            <AlertDescription>{NO_WORKING_TOKEN}</AlertDescription>
          </Alert>
        ) : null}
        {house.rooms_level ? <p className="m-0 text-sm text-muted-foreground">{ROOMS[house.rooms_level]}</p> : null}
        <ErrorAlert error={error} />

        <section className="flex flex-col gap-2" aria-label="Speaker tokens">
          <h3 className="m-0 text-sm font-semibold">Speaker tokens</h3>
          <ul className="m-0 flex list-none flex-col gap-1 p-0 text-sm">
            {(tokens.data ?? []).map((t) => (
              <li key={t.id} className="flex items-center justify-between gap-2" data-testid="speaker-token">
                <span>{t.label}</span>
                <Button type="button" variant="outline" size="sm" disabled={revoke.isPending} onClick={() => revoke.mutate(t.id)}>
                  Remove
                </Button>
              </li>
            ))}
          </ul>
          <div className="flex flex-wrap items-end gap-2">
            <Label className="text-sm">
              Name for this token
              <Input value={label} maxLength={60} onChange={(e) => setLabel(e.target.value)} placeholder="Home Assistant" />
            </Label>
            <Button type="button" disabled={mint.isPending || label.trim() === "" || house.speakers_need_sign_in} onClick={() => mint.mutate()}>
              Make a token
            </Button>
          </div>
          {minted ? (
            <div role="status" data-testid="speaker-token-once" className="flex flex-col gap-1 text-sm">
              <p className="m-0 font-semibold">{TOKEN_ONCE}</p>
              <code className="block break-all rounded-md bg-muted p-2 text-xs">{minted}</code>
            </div>
          ) : null}
        </section>

        <section className="flex flex-col gap-2" aria-label="What speakers may do">
          <h3 className="m-0 text-sm font-semibold">What speakers may do</h3>
          <Label className="flex items-center gap-2 text-sm font-normal">
            <Switch checked={ask} onCheckedChange={setAsk} aria-label={OPERATE_ASK} />
            {ask ? OPERATE_ASK : OPERATE_DO}
          </Label>
          <p className="m-0 text-sm text-muted-foreground">Always off limits: {(settings.data?.always_off_limits ?? []).join(", ")}.</p>
          <p className="m-0 text-sm text-muted-foreground">{LOCAL_COMMANDS_NOTE}</p>
          <Label className="text-sm">
            Also off limits
            <Textarea value={offLimits} rows={4} onChange={(e) => setOffLimits(e.target.value)} />
          </Label>
          <p className="m-0 text-xs text-muted-foreground">{OFF_LIMITS_HELP}</p>
          <div>
            <Button type="button" disabled={save.isPending} onClick={() => save.mutate()}>
              Save
            </Button>
          </div>
        </section>

        {(speakers.data ?? []).length > 0 ? (
          <section className="flex flex-col gap-2" aria-label="Speakers Lumogis has heard">
            <h3 className="m-0 text-sm font-semibold">Speakers Lumogis has heard</h3>
            <ul className="m-0 flex list-none flex-col gap-2 p-0">
              {(speakers.data ?? []).map((s) => (
                <SpeakerRow key={s.satellite_id} speaker={s} />
              ))}
            </ul>
            <p className="m-0 text-xs text-muted-foreground" data-testid="speaker-repairs-note">
              {REPAIRS_NOTE}
            </p>
          </section>
        ) : null}
        <AdminSpeakerIdentity />
      </div>
    </PageSection>
  );
}
