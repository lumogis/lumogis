// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Know who is asking" in Settings → Apps → Home Assistant → Speakers (LUM-1111): the household's
// voice add-on and trial, the speakers that are tested, and which phone and voiceprint belong to
// whom. An admin never sees who turned it on, and no single entry of anybody's log.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";

import {
  fetchSpeakerIdentityAdmin,
  fetchSpeakerLinkOptions,
  putSpeakerIdentityAdmin,
  putSpeakerIdentitySpeaker,
  putSpeakerLink,
  SPEAKER_IDENTITY_ADMIN_KEY,
  SPEAKER_LINK_OPTIONS_KEY,
  type SpeakerIdentityAdmin,
  type SpeakerLink,
  type SpeakerLinkOptions,
  type SpeakerLinkPut,
} from "../../api/speakerIdentity";
import { refreshShellState } from "../../api/meShell";
import { useAuth } from "../../auth/AuthProvider";
import { ConfirmDialog } from "../../components/page/ConfirmDialog";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { Checkbox } from "../../components/ui/checkbox";
import { Label } from "../../components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../../components/ui/select";
import { Switch } from "../../components/ui/switch";
import { describeError, type DescribedError } from "../../copy/errors";
import { formatDateTime } from "../../util/formatTimestamp";
import { BLOCKERS, CODES, houseReasonWords } from "../speaker/identityCopy";

const failure = (e: unknown, action: string): DescribedError => describeError(e, { action, codes: CODES });

function useAdminChange<T>(action: string, run: (v: T) => Promise<SpeakerIdentityAdmin>) {
  const qc = useQueryClient();
  const [error, setError] = useState<DescribedError | null>(null);
  const change = useMutation({
    mutationFn: run,
    onSuccess: (data) => {
      setError(null);
      qc.setQueryData(SPEAKER_IDENTITY_ADMIN_KEY, data);
    },
    onError: (e) => setError(failure(e, action)),
  });
  return { change, error };
}

export function AdminSpeakerIdentity(): JSX.Element | null {
  const { client } = useAuth();
  const [stopping, setStopping] = useState(false);
  const q = useQuery({ queryKey: SPEAKER_IDENTITY_ADMIN_KEY, queryFn: () => fetchSpeakerIdentityAdmin(client) });
  const house = useAdminChange("save that", (body: { voice_source: "none" | "voxprint"; trial_mode: boolean }) =>
    putSpeakerIdentityAdmin(client, body),
  );
  if (q.isPending) return null;
  if (q.isError) return <ErrorAlert error={failure(q.error, "load who is linked")} />;
  const data = q.data;
  const setVoices = (next: boolean) => house.change.mutate({ voice_source: next ? "voxprint" : "none", trial_mode: true });
  const on = data.voice_source !== "none";
  const counts = Object.entries(data.reason_counts).sort((a, b) => b[1] - a[1]);
  return (
    <section className="flex flex-col gap-3 border-t pt-4" aria-label="Know who is asking" data-testid="speaker-identity-admin">
      <h3 className="m-0 text-sm font-semibold">Know who is asking</h3>
      <p className="m-0 text-sm text-muted-foreground">
        With Voxprint and Bermuda in Home Assistant, a speaker can recognise a person by their voice and their phone in the same room, and
        then answer from that person's own things. Everyone else still gets only the house and general questions. The guide lists what to
        install and what this cannot protect against.
      </p>
      <ErrorAlert error={house.error} />
      <Label className="flex items-center gap-2 text-sm font-normal">
        <Switch
          checked={on}
          disabled={house.change.isPending}
          onCheckedChange={(next) => (next ? setVoices(true) : setStopping(true))}
        />
        Use the voices Voxprint hears
      </Label>
      <ConfirmDialog
        open={stopping}
        title="Stop using the voices?"
        description="Speakers stop recognising people. If you turn this on again, everybody starts their two weeks and tests again."
        confirmLabel="Stop"
        onConfirm={() => {
          setStopping(false);
          setVoices(false);
        }}
        onCancel={() => setStopping(false)}
      />
      {on ? (
        <>
          <Label className="flex items-center gap-2 text-sm font-normal">
            <Switch
              checked={data.trial_mode}
              disabled={house.change.isPending || (data.trial_mode && data.blockers.length > 0)}
              onCheckedChange={(trial) => house.change.mutate({ voice_source: "voxprint", trial_mode: trial })}
            />
            Trial: write down who would have been recognised, and say nothing personal
          </Label>
          {data.trial_mode && data.blockers.length > 0 ? (
            <section aria-label="Before the trial can end" className="text-sm">
              <h4 className="m-0 text-sm font-semibold">Before the trial can end</h4>
              <ul className="mb-0 mt-1 list-disc pl-5">
                {data.blockers.map((b) => (
                  <li key={b}>{BLOCKERS[b] ?? "Something is still missing."}</li>
                ))}
              </ul>
            </section>
          ) : null}
          {!data.trial_mode && data.speech_files_kept !== false ? (
            <Alert>
              <AlertDescription>
                Speakers say nothing personal while Home Assistant keeps spoken answers as sound files. Turn its speech cache off; the Home Assistant guide shows the lines.
              </AlertDescription>
            </Alert>
          ) : null}
          <Speakers data={data} />
          <Links data={data} />
          {counts.length > 0 ? (
            <section aria-label="The last 30 days" className="text-sm">
              <h4 className="m-0 text-sm font-semibold">The last 30 days</h4>
              <ul className="mb-0 mt-1 list-disc pl-5">
                {counts.map(([reason, n]) => (
                  <li key={reason}>
                    {houseReasonWords(reason)}: {n}
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

function Speakers({ data }: { data: SpeakerIdentityAdmin }): JSX.Element | null {
  const { client } = useAuth();
  const save = useAdminChange("save this speaker", (v: { id: string; personal: boolean; tested?: boolean }) =>
    putSpeakerIdentitySpeaker(client, v.id, { personal_answers: v.personal, tested: v.tested }),
  );
  if (data.speakers.length === 0) return null;
  return (
    <section aria-label="Speakers that may recognise people" className="flex flex-col gap-2 text-sm">
      <h4 className="m-0 text-sm font-semibold">Speakers that may recognise people</h4>
      <p className="m-0 text-muted-foreground">
        Tick a speaker as tested after its person asked 20 questions beside it, and 20 with the phone in the next room, where none may be
        recognised.
      </p>
      <ErrorAlert error={save.error} />
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {data.speakers.map((s) => (
          <li key={s.satellite_id} className="flex flex-wrap items-center gap-x-4 gap-y-1" data-testid="identity-speaker">
            <span className="font-medium">{s.label || s.satellite_id}</span>
            <Label className="flex items-center gap-2 font-normal">
              <Checkbox
                aria-label={`Personal answers at ${s.label || s.satellite_id}`}
                checked={s.personal_answers}
                disabled={save.change.isPending}
                onCheckedChange={(v) => save.change.mutate({ id: s.satellite_id, personal: v === true })}
              />
              Personal answers
            </Label>
            <Label className="flex items-center gap-2 font-normal">
              <Checkbox
                aria-label={`${s.label || s.satellite_id} is tested`}
                checked={s.tested_at !== null}
                disabled={save.change.isPending}
                onCheckedChange={(v) => save.change.mutate({ id: s.satellite_id, personal: s.personal_answers, tested: v === true })}
              />
              Tested{s.tested_at ? ` ${formatDateTime(s.tested_at, { withTime: false })}` : ""}
            </Label>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Links({ data }: { data: SpeakerIdentityAdmin }): JSX.Element {
  const { client } = useAuth();
  const [editing, setEditing] = useState<string | null>(null);
  const options = useQuery({
    queryKey: SPEAKER_LINK_OPTIONS_KEY,
    queryFn: () => fetchSpeakerLinkOptions(client),
    enabled: editing !== null,
    staleTime: 60_000,
    retry: false,
  });
  const save = useAdminChange("save this link", async (v: { user: string; body: SpeakerLinkPut }) => {
    const out = await putSpeakerLink(client, v.user, v.body);
    setEditing(null);
    refreshShellState();
    return out;
  });
  return (
    <section aria-label="Whose phone and voice" className="flex flex-col gap-2 text-sm">
      <h4 className="m-0 text-sm font-semibold">Whose phone and voice</h4>
      <p className="m-0 text-muted-foreground">
        After you link someone they confirm it and turn it on themselves in Settings, You, Speakers. Changing a link turns it off again.
      </p>
      <ErrorAlert error={save.error ?? (options.isError ? failure(options.error, "read Home Assistant") : null)} />
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {data.links.map((l) => (
          <li key={l.user_id} className="flex flex-col gap-2" data-testid="identity-link">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>
                <span className="font-medium">{l.name}</span>{" "}
                <span className="text-muted-foreground">{l.ha_person_entity ? "linked" : "not linked"}</span>
              </span>
              {editing === l.user_id ? null : (
                <Button type="button" variant="outline" size="sm" aria-label={`Link ${l.name}`} onClick={() => setEditing(l.user_id)}>
                  {l.ha_person_entity ? "Change" : "Link"}
                </Button>
              )}
            </div>
            {editing === l.user_id && options.data ? (
              <LinkForm
                link={l}
                options={options.data}
                busy={save.change.isPending}
                onSave={(body) => save.change.mutate({ user: l.user_id, body })}
                onCancel={() => setEditing(null)}
              />
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}

type Pick = { entity_id: string; name: string };

function Picker({ label, value, options, onChange }: { label: string; value: string | null; options: Pick[]; onChange: (v: string) => void }): JSX.Element {
  const id = useId();
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select value={value} onValueChange={(v) => onChange(String(v))}>
        <SelectTrigger id={id} aria-label={label} className="w-full sm:w-72">
          <SelectValue>{(v: string | null) => options.find((o) => o.entity_id === v)?.name ?? "Choose"}</SelectValue>
        </SelectTrigger>
        <SelectContent>
          {options.map((o) => (
            <SelectItem key={o.entity_id} value={o.entity_id}>
              {o.name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

function LinkForm({
  link,
  options,
  busy,
  onSave,
  onCancel,
}: {
  link: SpeakerLink;
  options: SpeakerLinkOptions;
  busy: boolean;
  onSave: (body: SpeakerLinkPut) => void;
  onCancel: () => void;
}): JSX.Element {
  const [person, setPerson] = useState(link.ha_person_entity);
  const [phone, setPhone] = useState(link.presence_entity);
  const [voice, setVoice] = useState(link.voiceprint_entity);
  const ready = person !== null && phone !== null && voice !== null;
  return (
    <div className="flex flex-col gap-3 rounded-md border border-border p-3">
      {options.phones.length === 0 || options.voiceprints.length === 0 ? (
        <p className="m-0">Home Assistant shows no phone or no voiceprint yet. Set up Bermuda and Voxprint there first.</p>
      ) : null}
      <Picker label="Person in Home Assistant" value={person} options={options.persons} onChange={setPerson} />
      <Picker label="Their phone (Bermuda)" value={phone} options={options.phones} onChange={setPhone} />
      <Picker label="Their voiceprint (Voxprint)" value={voice} options={options.voiceprints} onChange={setVoice} />
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="sm"
          disabled={busy || !ready}
          onClick={() => onSave({ ha_person_entity: person, presence_entity: phone, voiceprint_entity: voice })}
        >
          Save link
        </Button>
        {link.ha_person_entity ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => onSave({ ha_person_entity: null, presence_entity: null, voiceprint_entity: null })}
          >
            Remove link
          </Button>
        ) : null}
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
