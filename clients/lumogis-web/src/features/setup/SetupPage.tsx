// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-981 — "Create the admin account". Mounted outside <RequireAuth> at /setup. The first
// person to open a new Lumogis creates the household admin here; Core allows it only once.

import { useEffect, useState, type FormEvent, type JSX } from "react";
import { Navigate, useNavigate } from "react-router-dom";

import { SetupClaimError, claimSetup, getNoLocalModel, type NoLocalModelReason } from "../../api/setup";
import { useAuth } from "../../auth/AuthProvider";
import { GPU_SETUP_DOCS_URL, SIGN_IN_DOC_URL, docUrl } from "../../copy/docLinks";
import {
  NO_MODEL_TITLE,
  SETUP_GUIDE_LINK,
  SETUP_ONLINE_LINE,
  SETUP_OPERATOR_LINE,
  checkReasonLine,
} from "../../copy/standardModel";
import { AUTH_LINK_CLASS, AuthCard } from "../auth/AuthCard";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ModelDownloadStatus } from "./ModelDownloadStatus";

const MIN_PASSWORD_LENGTH = 12;

// LUM-1009 (A1): plain sentences. The settings-file name lives only in the disclosure.
export const HOST_NOT_ALLOWED_COPY =
  "You opened Lumogis at an address it does not recognise as this computer. Open it on the computer that runs Lumogis (http://localhost), or at that computer's network address, for example http://192.168.1.20.";
export const ORIGIN_MISMATCH_COPY =
  "Your browser reached Lumogis through a different address than the page shows. Open Lumogis directly at this computer's address and try again.";
export const OWN_ADDRESS_SUMMARY = "Reaching Lumogis through your own web address?";
export const OWN_ADDRESS_BODY =
  "The person who installed Lumogis adds that address as LUMOGIS_PUBLIC_ORIGIN in its settings file, then restarts it.";
export const PASSWORD_422_COPY = "Use a password of at least 12 characters.";
export const EMAIL_422_COPY =
  "Check the email address. Use an ordinary address, for example name@example.com.";
const TROUBLESHOOTING_URL = docUrl("docs/guides/troubleshooting.md", "lumogis-web-doesnt-open");

interface Failure {
  message: string;
  /** Setup is over (409) or the outcome is unknown (500): offer "Go to sign in". */
  offerSignIn: boolean;
  alreadyCreated: boolean;
  /** Show the "your own web address" disclosure (an address problem). */
  addressHelp?: boolean;
}

function failureFor(err: unknown): Failure {
  if (err instanceof SetupClaimError) {
    if (err.status === 409) {
      return {
        message: "The admin account on this Lumogis has already been created.",
        offerSignIn: true,
        alreadyCreated: true,
      };
    }
    if (err.status === 403 && err.detail === "setup_host_not_allowed") {
      return {
        message: HOST_NOT_ALLOWED_COPY,
        offerSignIn: false,
        alreadyCreated: false,
        addressHelp: true,
      };
    }
    if (err.status === 403 && err.detail === "origin mismatch") {
      return {
        message: ORIGIN_MISMATCH_COPY,
        offerSignIn: false,
        alreadyCreated: false,
        addressHelp: true,
      };
    }
    if (err.status === 422) {
      // Fixed sentences only: the raw detail is Core's wording and never shown.
      return {
        message: typeof err.detail === "string" && /password/i.test(err.detail) ? PASSWORD_422_COPY : EMAIL_422_COPY,
        offerSignIn: false,
        alreadyCreated: false,
      };
    }
    if (err.status === 429) {
      return {
        message: "Too many attempts. Try again in a minute.",
        offerSignIn: false,
        alreadyCreated: false,
      };
    }
    if (err.status === 503) {
      // database_unavailable: the claim rolled back, so no account exists yet.
      // Offering "Go to sign in" here would lead to a sign-in form with no account.
      return {
        message: "Lumogis could not reach its database. Try again.",
        offerSignIn: false,
        alreadyCreated: false,
      };
    }
  }
  return {
    message: "Lumogis could not create the account. Try again.",
    offerSignIn: true,
    alreadyCreated: false,
  };
}

export function SetupPage(): JSX.Element {
  const { needsSetup, status, adoptSession, leaveSetup } = useAuth();
  const navigate = useNavigate();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  // True from the moment the claim succeeded. After adoptSession `needsSetup` turns false in
  // the same render pass as navigate("/chat"); without this the "not needed" redirect to "/"
  // could win.
  const [done, setDone] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [mismatch, setMismatch] = useState(false);
  // LUM-1085: why this home will have no AI model on this computer.
  const [noModel, setNoModel] = useState<NoLocalModelReason | null>(null);

  useEffect(() => {
    let cancelled = false;
    void getNoLocalModel().then((reason) => {
      if (!cancelled) setNoModel(reason);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  if (status === "loading" && !done) {
    return (
      <main className="flex min-h-svh items-center justify-center p-4">
        <LoadingPlaceholder label="Loading…" className="w-full max-w-sm">
          <SkeletonText lines={3} />
        </LoadingPlaceholder>
      </main>
    );
  }
  if (!needsSetup && !busy && !done) return <Navigate to="/" replace />;

  function goToSignIn(): void {
    leaveSetup();
    navigate("/");
  }

  async function onSubmit(e: FormEvent): Promise<void> {
    e.preventDefault();
    if (busy) return;
    setFailure(null);
    if (password !== confirm) {
      setMismatch(true);
      return;
    }
    setMismatch(false);
    setBusy(true);
    try {
      const response = await claimSetup(email.trim(), password);
      setDone(true);
      adoptSession(response);
      navigate("/chat");
    } catch (err) {
      setFailure(failureFor(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthCard
      title="Create the admin account"
      titleId="lumogis-setup-title"
      description="This is the first account on this Lumogis. It becomes the household admin, and you can invite everyone else afterwards. It can only be created once. If you used this Lumogis without signing in before, your documents, chats and settings move to this account."
    >
      <div className="mb-4 empty:hidden">
        <ModelDownloadStatus variant="card" />
      </div>
      {noModel !== null ? (
        <Alert role={undefined} data-testid="setup-no-model" className="mb-4">
          <AlertDescription className="text-foreground">
            <h2 className="m-0 text-sm font-semibold">{NO_MODEL_TITLE}</h2>
            <p className="m-0 mt-1">
              {noModel === "operator" ? SETUP_OPERATOR_LINE : checkReasonLine(noModel, null)}{" "}
              <a href={GPU_SETUP_DOCS_URL} target="_blank" rel="noopener noreferrer" className={AUTH_LINK_CLASS}>
                {SETUP_GUIDE_LINK}
              </a>
            </p>
            <p className="m-0 mt-1">{SETUP_ONLINE_LINE}</p>
          </AlertDescription>
        </Alert>
      ) : null}
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => void onSubmit(e)}
        aria-labelledby="lumogis-setup-title"
        data-testid="setup-form"
      >
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="lumogis-setup-email">Email</Label>
          <Input
            id="lumogis-setup-email"
            type="email"
            autoComplete="username"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            disabled={busy}
          />
          <p className="m-0 text-xs text-muted-foreground">
            Use an ordinary email address, for example name@example.com. Addresses ending in .local
            or .test are not accepted.
          </p>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="lumogis-setup-password">Password</Label>
          <Input
            id="lumogis-setup-password"
            type="password"
            autoComplete="new-password"
            required
            minLength={MIN_PASSWORD_LENGTH}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            disabled={busy}
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="lumogis-setup-confirm">Confirm password</Label>
          <Input
            id="lumogis-setup-confirm"
            type="password"
            autoComplete="new-password"
            required
            minLength={MIN_PASSWORD_LENGTH}
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            disabled={busy}
          />
          <p className="m-0 text-xs text-muted-foreground">At least {MIN_PASSWORD_LENGTH} characters.</p>
        </div>
        {mismatch && (
          <Alert variant="destructive">
            <AlertDescription>The two passwords do not match.</AlertDescription>
          </Alert>
        )}
        {failure !== null && (
          <Alert variant="destructive">
            <AlertDescription>{failure.message}</AlertDescription>
          </Alert>
        )}
        {failure?.addressHelp && (
          <details className="text-sm text-muted-foreground" data-testid="setup-address-help">
            <summary className="cursor-pointer">{OWN_ADDRESS_SUMMARY}</summary>
            <p className="m-0 mt-1">
              {OWN_ADDRESS_BODY}{" "}
              <a
                href={TROUBLESHOOTING_URL}
                target="_blank"
                rel="noopener noreferrer"
                className={AUTH_LINK_CLASS}
              >
                Troubleshooting
              </a>
            </p>
          </details>
        )}
        {failure?.offerSignIn && (
          <Button type="button" variant="default" onClick={goToSignIn}>
            Go to sign in
          </Button>
        )}
        {failure?.alreadyCreated && (
          <p className="m-0 text-sm text-muted-foreground">
            If you didn&apos;t create it, someone else on your network did. Remove this install and
            start again (see the{" "}
            <a href={SIGN_IN_DOC_URL} target="_blank" rel="noopener noreferrer" className={AUTH_LINK_CLASS}>
              quickstart
            </a>
            ).
          </p>
        )}
        <Button type="submit" disabled={busy}>
          {busy ? "Creating…" : "Create account"}
        </Button>
      </form>
    </AuthCard>
  );
}
