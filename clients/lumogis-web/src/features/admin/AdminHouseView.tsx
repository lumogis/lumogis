// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Apps → Home Assistant (LUM-908): a connection page, not a house page. It takes
// an address and a token (Home Assistant) or an address and a sign-in (Frigate), tests them,
// and switches each on or off. It shows no device, state or event. The token and the
// password are write-only: no response carries them, so their fields are never prefilled.
// What a Test answers is computed by the server; the Web only shows it.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent, type JSX } from "react";

import {
  confirmFrigateCertificate,
  fetchHouse,
  HOUSE_QUERY_KEY,
  putFrigate,
  putHomeAssistant,
  removeHouse,
  setHouseEnabled,
  setHouseSpeech,
  testHouse,
  type HouseKind,
  type HousePublic,
  type HouseTestResult,
} from "../../api/house";
import { useAuth } from "../../auth/AuthProvider";
import { AdminSpeakersSection } from "./AdminSpeakersSection";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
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
import { Checkbox } from "../../components/ui/checkbox";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { Switch } from "../../components/ui/switch";
import { notifyDone } from "@/copy/feedback";
import { describeError, type DescribedError } from "../../copy/errors";
import {
  ANSWERS_NOTE,
  CERT_CHANGED_NOTE,
  CERT_DIALOG_BODY,
  CERT_DIALOG_TITLE,
  EXCLUDED_HELP,
  excludedSummary,
  FRIGATE_INTRO,
  FRIGATE_NO_SIGN_IN_WARNING,
  HA_ADMIN_TOKEN_WARNING,
  HA_INTRO,
  HA_TOKEN_HELP,
  NEW_CERT_DIALOG_BODY,
  NEW_CERT_DIALOG_TITLE,
  NEW_CERT_LABEL,
  OLD_CERT_LABEL,
  SPEECH_HELP,
  SPEECH_SWITCH_LABEL,
  SPEECH_TITLE,
  speechStatus,
  unknownCameraWarning,
} from "./houseCopy";

const ACTION_CODES = {
  invalid_url: "That address isn't allowed. A private address may need to be listed by whoever runs the server.",
  token_required: "Paste the access token the first time.",
  bad_camera_name: "A camera name can use letters, digits, _ and - only.",
  not_configured: "Save the address first.",
  certificate_changed: "The server now shows a different certificate. Run Test again and compare.",
  not_https: "Only an https address has a certificate.",
  unreachable: "Lumogis couldn't reach the server to read its certificate.",
  credential_unavailable: "The saved details can't be read. Save them again.",
} as const;

function failure(e: unknown, action: string): DescribedError {
  return describeError(e, { action, codes: ACTION_CODES, statuses: { 403: "Admin role required." } });
}

/** The fingerprint a Test verdict asks the admin to confirm, if it asks for one. */
function offeredFingerprint(result: HouseTestResult | null): string | null {
  if (result?.code !== "certificate_unconfirmed" && result?.code !== "certificate_changed") return null;
  return result.fingerprint_sha256 || null;
}

function Fingerprint({ label, value, testId }: { label: string; value: string; testId: string }): JSX.Element {
  return (
    <div role="group" aria-labelledby={`${testId}-label`} className="flex flex-col gap-1">
      <span id={`${testId}-label`} className="text-sm font-medium">
        {label}
      </span>
      <code className="block break-all rounded-md bg-muted p-2 text-xs" data-testid={testId}>
        {value}
      </code>
    </div>
  );
}

function VerdictLine({ result }: { result: HouseTestResult }): JSX.Element {
  return (
    <div className="flex flex-col gap-1 text-sm" data-testid="house-verdict" data-code={result.code}>
      <p role="status" className={result.ok ? "m-0 font-semibold text-success" : "m-0 font-semibold text-warning"}>
        {result.detail}
      </p>
      {result.ok && (result.version || result.time_zone) ? (
        <p className="m-0 text-muted-foreground">
          {result.version ? `Version ${result.version}. ` : ""}
          {result.time_zone ? `Time zone ${result.time_zone}.` : ""}
        </p>
      ) : null}
    </div>
  );
}

function OnOff({
  kind,
  label,
  enabled,
  busy,
  onChange,
}: {
  kind: HouseKind;
  label: string;
  enabled: boolean;
  busy: boolean;
  onChange: (kind: HouseKind, on: boolean) => void;
}): JSX.Element {
  const id = `house-${kind}-enabled`;
  return (
    <div className="flex items-center gap-2">
      <Switch id={id} checked={enabled} disabled={busy} onCheckedChange={(on) => onChange(kind, on)} aria-label={label} />
      <Label htmlFor={id} className="text-sm">
        {enabled ? "On" : "Off"}
      </Label>
    </div>
  );
}

export function AdminHouseView(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: HOUSE_QUERY_KEY, queryFn: () => fetchHouse(client) });

  const [haUrl, setHaUrl] = useState("");
  const [haToken, setHaToken] = useState("");
  const [frUrl, setFrUrl] = useState("");
  const [frUser, setFrUser] = useState("");
  const [frPass, setFrPass] = useState("");
  const [excluded, setExcluded] = useState<string[]>([]);
  const [extraCamera, setExtraCamera] = useState("");
  const [haVerdict, setHaVerdict] = useState<HouseTestResult | null>(null);
  const [frVerdict, setFrVerdict] = useState<HouseTestResult | null>(null);
  const [error, setError] = useState<DescribedError | null>(null);
  const [removing, setRemoving] = useState<HouseKind | null>(null);
  const [certOpen, setCertOpen] = useState(false);

  // NOTE: any change of the server data re-seeds every field, so an unsaved edit in one card is
  // lost when the other card saves or a switch flips. Fold into the page when it is next reworked.
  useEffect(() => {
    const d = q.data;
    if (!d) return;
    setHaUrl(d.home_assistant.base_url ?? "");
    setFrUrl(d.frigate.base_url ?? "");
    setExcluded(d.frigate.excluded_cameras);
    // The token and the password never come from the server: blank means "keep the stored one".
    setHaToken("");
    setFrPass("");
  }, [q.data]);

  useEffect(() => {
    if (q.data && !q.data.frigate.signs_in) setFrUser("");
  }, [q.data]);

  function adopt(data: HousePublic): void {
    qc.setQueryData(HOUSE_QUERY_KEY, data);
    setError(null);
  }

  const saveHa = useMutation({
    mutationFn: () => putHomeAssistant(client, { base_url: haUrl.trim(), ...(haToken ? { token: haToken } : {}) }),
    onSuccess: (data) => {
      adopt(data);
      setHaVerdict(null);
      notifyDone("Saved. Run Test to check it.");
    },
    onError: (e) => setError(failure(e, "save the Home Assistant details")),
  });
  const saveFr = useMutation({
    mutationFn: () =>
      putFrigate(client, {
        base_url: frUrl.trim(),
        // Left out when untouched: the server never sends the sign-in back, and an empty
        // username would clear it.
        ...(frUser.trim() ? { username: frUser.trim() } : {}),
        ...(frPass ? { password: frPass } : {}),
        excluded_cameras: excluded,
      }),
    onSuccess: (data) => {
      adopt(data);
      setFrVerdict(null);
      notifyDone("Saved. Run Test to check it.");
    },
    onError: (e) => setError(failure(e, "save the camera details")),
  });
  const toggle = useMutation({
    mutationFn: (v: { kind: HouseKind; on: boolean }) => setHouseEnabled(client, v.kind, v.on),
    onSuccess: (data) => adopt(data),
    onError: (e) => setError(failure(e, "switch it on or off")),
  });
  const speechToggle = useMutation({
    mutationFn: (on: boolean) => setHouseSpeech(client, on),
    onSuccess: (data) => adopt(data),
    onError: (e) => setError(failure(e, "switch it on or off")),
  });
  const remove = useMutation({
    mutationFn: (kind: HouseKind) => removeHouse(client, kind),
    onSuccess: (data, kind) => {
      adopt(data);
      if (kind === "home-assistant") setHaVerdict(null);
      else setFrVerdict(null);
      notifyDone("Removed.");
    },
    onError: (e) => setError(failure(e, "remove it")),
  });
  const test = useMutation({
    mutationFn: (kind: HouseKind) => testHouse(client, kind),
    onSuccess: (result, kind) => {
      setError(null);
      if (kind === "home-assistant") setHaVerdict(result);
      else {
        setFrVerdict(result);
        if (offeredFingerprint(result)) setCertOpen(true);
      }
      void qc.invalidateQueries({ queryKey: HOUSE_QUERY_KEY });
    },
    onError: (e) => setError(failure(e, "test the connection")),
  });
  const confirmCert = useMutation({
    mutationFn: (fp: string) => confirmFrigateCertificate(client, fp),
    onSuccess: (data) => {
      adopt(data);
      setCertOpen(false);
      setFrVerdict(null);
      notifyDone("Certificate confirmed. Run Test again.");
    },
    onError: (e) => {
      setCertOpen(false);
      setError(failure(e, "confirm the certificate"));
    },
  });

  if (q.isPending) {
    return (
      <LoadingPlaceholder label="Loading…">
        <SkeletonText lines={6} />
      </LoadingPlaceholder>
    );
  }
  if (q.isError || !q.data) {
    return (
      <ErrorState
        message={describeError(q.error, { action: "load the Home Assistant settings" }).message}
        onRetry={() => void q.refetch()}
      />
    );
  }

  const ha = q.data.home_assistant;
  const fr = q.data.frigate;
  const speechLine = speechStatus(q.data.speech);
  const busy = saveHa.isPending || saveFr.isPending || toggle.isPending || speechToggle.isPending || remove.isPending || test.isPending;
  const known = frVerdict?.known_cameras ?? null;
  // Names match without case (as the server does), so "Porch" and "porch" are one checkbox.
  const sameCamera = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
  const cameraNames = [...(known ?? []), ...excluded]
    .filter((n, i, all) => all.findIndex((m) => sameCamera(m, n)) === i)
    .sort();
  const unknownSaved = known && frVerdict?.known_cameras_source === "config" ? fr.excluded_cameras.filter((n) => !known.some((k) => k.toLowerCase() === n.toLowerCase())) : [];
  const excludedReal = known ? excluded.filter((n) => known.some((k) => sameCamera(k, n))).length : 0;

  const offered = offeredFingerprint(frVerdict);
  const replacing = frVerdict?.code === "certificate_changed";

  function toggleCamera(name: string, on: boolean): void {
    setExcluded((cur) => {
      const others = cur.filter((n) => !sameCamera(n, name));
      return on ? [...others, name] : others;
    });
  }
  function addCamera(): void {
    const name = extraCamera.trim();
    if (name) toggleCamera(name, true);
    setExtraCamera("");
  }
  const onSubmitHa = (e: FormEvent): void => {
    e.preventDefault();
    if (!busy) saveHa.mutate();
  };
  const onSubmitFr = (e: FormEvent): void => {
    e.preventDefault();
    if (!busy) saveFr.mutate();
  };

  return (
    <div data-testid="admin-house" className="flex min-w-0 max-w-full flex-col gap-2">
      <p className="m-0 text-sm text-muted-foreground">{HA_INTRO}</p>
      <ErrorAlert error={error} />

      <PageSection title="Home Assistant" description="Where your home's state and log are read from.">
        <form onSubmit={onSubmitHa} className="flex flex-col gap-4" data-testid="house-ha-card">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="house-ha-url">Address</Label>
            <Input
              id="house-ha-url"
              required
              placeholder="http://homeassistant.local:8123"
              value={haUrl}
              onChange={(e) => setHaUrl(e.target.value)}
              disabled={busy}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="house-ha-token">Access token</Label>
            <Input
              id="house-ha-token"
              type="password"
              autoComplete="new-password"
              placeholder={ha.configured ? "•••••••• (leave blank to keep)" : ""}
              value={haToken}
              onChange={(e) => setHaToken(e.target.value)}
              disabled={busy}
            />
            <p className="m-0 text-xs text-muted-foreground">{HA_TOKEN_HELP}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" disabled={busy} data-testid="house-ha-save">
              {saveHa.isPending ? "Saving…" : "Save"}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={busy || !ha.configured}
              onClick={() => test.mutate("home-assistant")}
              data-testid="house-ha-test"
            >
              {test.isPending && test.variables === "home-assistant" ? "Testing…" : "Test connection"}
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={busy || !ha.configured}
              onClick={() => setRemoving("home-assistant")}
              data-testid="house-ha-remove"
            >
              Remove
            </Button>
            {ha.configured ? (
              <OnOff
                kind="home-assistant"
                label="Home Assistant on or off"
                enabled={ha.enabled}
                busy={busy}
                onChange={(kind, on) => toggle.mutate({ kind, on })}
              />
            ) : null}
          </div>
          {haVerdict ? <VerdictLine result={haVerdict} /> : null}
          {haVerdict?.admin_token ? (
            <Alert role="note" data-testid="house-admin-token-warning">
              <AlertDescription>{HA_ADMIN_TOKEN_WARNING}</AlertDescription>
            </Alert>
          ) : null}
        </form>
      </PageSection>

      {ha.configured ? (
        <PageSection title={SPEECH_TITLE}>
          <div className="flex flex-col gap-2" data-testid="house-speech">
            <div className="flex items-center gap-2">
              <Switch
                id="house-speech-enabled"
                checked={q.data.speech.enabled}
                disabled={busy}
                onCheckedChange={(on) => speechToggle.mutate(on)}
                aria-label={SPEECH_SWITCH_LABEL}
              />
              <Label htmlFor="house-speech-enabled" className="text-sm">
                {SPEECH_SWITCH_LABEL}
              </Label>
            </div>
            <p className="m-0 text-xs text-muted-foreground">{SPEECH_HELP}</p>
            {speechLine ? (
              <p role="status" className="m-0 text-sm" data-testid="house-speech-status">
                {speechLine}
              </p>
            ) : null}
          </div>
        </PageSection>
      ) : null}

      <PageSection title="Cameras (Frigate)" description="Optional. Adds who was at the door to the answers.">
        <form onSubmit={onSubmitFr} className="flex flex-col gap-4" data-testid="house-frigate-card">
          <p className="m-0 text-sm text-muted-foreground">{FRIGATE_INTRO}</p>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="house-fr-url">Address</Label>
            <Input
              id="house-fr-url"
              required
              placeholder="https://frigate.local:8971"
              value={frUrl}
              onChange={(e) => setFrUrl(e.target.value)}
              disabled={busy}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="house-fr-user">Username</Label>
            <Input
              id="house-fr-user"
              autoComplete="off"
              value={frUser}
              onChange={(e) => setFrUser(e.target.value)}
              disabled={busy}
              placeholder={fr.signs_in ? "(saved)" : ""}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="house-fr-pass">Password</Label>
            <Input
              id="house-fr-pass"
              type="password"
              autoComplete="new-password"
              placeholder={fr.signs_in ? "•••••••• (leave blank to keep)" : ""}
              value={frPass}
              onChange={(e) => setFrPass(e.target.value)}
              disabled={busy}
            />
          </div>
          {fr.configured && !fr.signs_in && !frUser.trim() ? (
            <Alert role="note" data-testid="house-no-signin-warning">
              <AlertDescription>{FRIGATE_NO_SIGN_IN_WARNING}</AlertDescription>
            </Alert>
          ) : null}

          <fieldset className="m-0 flex flex-col gap-2 border-0 p-0" data-testid="house-excluded">
            <legend className="mb-1 text-sm font-medium">Cameras Lumogis may not read</legend>
            <p className="m-0 text-xs text-muted-foreground" data-testid="house-excluded-help">
              {EXCLUDED_HELP}
            </p>
            {cameraNames.length > 0 ? (
              <ul role="list" className="m-0 flex list-none flex-col gap-1 p-0">
                {cameraNames.map((name) => (
                  <li key={name} className="flex items-center gap-2">
                    <Checkbox
                      id={`house-cam-${name}`}
                      checked={excluded.some((n) => sameCamera(n, name))}
                      disabled={busy}
                      onCheckedChange={(on) => toggleCamera(name, Boolean(on))}
                    />
                    <Label htmlFor={`house-cam-${name}`} className="text-sm">
                      {name}
                    </Label>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="m-0 text-xs text-muted-foreground">Run Test to list your cameras, or type a name below.</p>
            )}
            <div className="flex items-end gap-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="house-cam-extra" className="text-xs">
                  Add a camera by name
                </Label>
                <Input
                  id="house-cam-extra"
                  value={extraCamera}
                  onChange={(e) => setExtraCamera(e.target.value)}
                  disabled={busy}
                  className="max-w-48"
                />
              </div>
              <Button type="button" variant="outline" disabled={busy || !extraCamera.trim()} onClick={addCamera}>
                Add
              </Button>
            </div>
            {unknownSaved.map((n) => (
              <p key={n} role="note" className="m-0 text-sm text-warning" data-testid="house-unknown-camera">
                {unknownCameraWarning(n)}
              </p>
            ))}
            {known ? (
              <p className="m-0 text-sm" data-testid="house-excluded-summary">
                {excludedSummary(excludedReal, Math.max(known.length - excludedReal, 0))}
              </p>
            ) : null}
          </fieldset>

          {fr.needs_attention ? (
            <Alert role="note" data-testid="house-cert-attention">
              <AlertDescription>{CERT_CHANGED_NOTE}</AlertDescription>
            </Alert>
          ) : null}
          {fr.certificate_pinned ? (
            <p className="m-0 text-xs text-muted-foreground" data-testid="house-cert-pinned">
              Certificate confirmed. Fingerprint {fr.fingerprint_sha256}
            </p>
          ) : null}

          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" disabled={busy} data-testid="house-fr-save">
              {saveFr.isPending ? "Saving…" : "Save"}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={busy || !fr.configured}
              onClick={() => test.mutate("frigate")}
              data-testid="house-fr-test"
            >
              {test.isPending && test.variables === "frigate" ? "Testing…" : "Test connection"}
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={busy || !fr.configured}
              onClick={() => setRemoving("frigate")}
              data-testid="house-fr-remove"
            >
              Remove
            </Button>
            {fr.configured ? (
              <OnOff
                kind="frigate"
                label="Cameras on or off"
                enabled={fr.enabled}
                busy={busy}
                onChange={(kind, on) => toggle.mutate({ kind, on })}
              />
            ) : null}
          </div>
          {frVerdict ? <VerdictLine result={frVerdict} /> : null}
          {offered ? (
            <Button type="button" variant="outline" onClick={() => setCertOpen(true)} data-testid="house-cert-review">
              Review the certificate
            </Button>
          ) : null}
        </form>
      </PageSection>

      {q.data.home_assistant.configured ? <AdminSpeakersSection house={q.data} /> : null}

      <p className="m-0 text-sm text-muted-foreground" data-testid="house-answers-note">
        {ANSWERS_NOTE}
      </p>

      <AlertDialog open={certOpen} onOpenChange={setCertOpen}>
        <AlertDialogContent data-testid="house-cert-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>{replacing ? NEW_CERT_DIALOG_TITLE : CERT_DIALOG_TITLE}</AlertDialogTitle>
            <AlertDialogDescription>{replacing ? NEW_CERT_DIALOG_BODY : CERT_DIALOG_BODY}</AlertDialogDescription>
          </AlertDialogHeader>
          {replacing ? (
            <>
              <Fingerprint label={OLD_CERT_LABEL} value={fr.fingerprint_sha256 ?? "Not recorded"} testId="house-cert-old-fingerprint" />
              <Fingerprint label={NEW_CERT_LABEL} value={offered ?? ""} testId="house-cert-fingerprint" />
            </>
          ) : (
            <code className="block break-all rounded-md bg-muted p-2 text-xs" data-testid="house-cert-fingerprint">
              {offered ?? ""}
            </code>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={confirmCert.isPending}>Cancel</AlertDialogCancel>
            <AlertDialogAction
              disabled={confirmCert.isPending || !offered}
              onClick={() => offered && confirmCert.mutate(offered)}
            >
              Confirm this certificate
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={removing !== null} onOpenChange={(open) => !open && setRemoving(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Remove these details?</AlertDialogTitle>
            <AlertDialogDescription>
              Lumogis forgets the address and the saved sign-in, and stops answering questions about your home from it. Removing the cameras also forgets which cameras Lumogis may not read.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructiveSolid"
              onClick={() => {
                const kind = removing;
                setRemoving(null);
                if (kind) remove.mutate(kind);
              }}
            >
              Remove
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
