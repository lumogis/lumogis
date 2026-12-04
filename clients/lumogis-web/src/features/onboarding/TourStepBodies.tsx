// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
//
// LUM-1009 — the bodies of the tour's steps (components only; the step LIST is tourSteps.tsx).
// No step asks for an address or a token, and none hedges.

import { type JSX } from "react";

import { Button } from "@/components/ui/button";
import { REMOTE_ACCESS_DOC_URL } from "../../copy/docLinks";
import { PhoneAppBody } from "../install/PhoneAppBody";
import { ModelDownloadStatus } from "../setup/ModelDownloadStatus";
import { useModelDownload } from "../setup/useModelDownload";
import type { TourStepProps } from "./tourSteps";

export function HouseholdStep({ allowsShared }: { allowsShared: boolean }): JSX.Element {
  return (
    <div className="flex flex-col gap-3">
      <p className="m-0">Welcome to your Lumogis household.</p>
      {allowsShared ? (
        <p className="m-0">
          What you add stays private to you unless you share it. You can also see what others share
          with the household.
        </p>
      ) : (
        <p className="m-0">
          What you add stays private to you. Sharing with the household is not turned on for your
          account; an admin can change that.
        </p>
      )}
    </div>
  );
}

export function WelcomeStep(): JSX.Element {
  return (
    <div className="flex flex-col gap-3">
      <p className="m-0">
        Lumogis is a private assistant for your household. It reads the documents you give it and
        answers your questions about them, on this computer.
      </p>
      <p className="m-0">This tour takes a minute. You can skip it at any time.</p>
    </div>
  );
}

export function FirstDocumentStep({ busy, onHandoff }: TourStepProps): JSX.Element {
  const models = useModelDownload();
  const downloading =
    models !== null && (models.state === "checking" || models.state === "waiting_for_ollama" || models.state === "downloading");
  return (
    <div className="flex flex-col gap-3">
      <p className="m-0">
        Upload a file, such as a letter, a manual or a recipe, and ask about it in chat.
      </p>
      <p className="m-0">
        Documents, feeds and Paperless can be connected later in{" "}
        <strong>Settings → Documents, feeds and pages</strong>.
      </p>
      {downloading && (
        <p className="m-0 text-sm text-muted-foreground">
          Lumogis reads it as soon as its AI model has downloaded.
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {/* The label states BOTH facts it must not lose to rewording: where it goes, and that
            it ends the tour. Onboarding completion is recorded at most once and there is no
            un-complete, so a label reading only "Upload a file" would be a lie by omission. */}
        <Button
          type="button"
          variant="outline"
          className="h-auto whitespace-normal py-2 text-left"
          onClick={() => onHandoff("/documents")}
          disabled={busy}
        >
          Upload a file — this finishes the tour
        </Button>
      </div>
    </div>
  );
}

export function AiStep({ busy, onHandoff }: TourStepProps): JSX.Element {
  return (
    <div className="flex flex-col gap-3">
      <p className="m-0">
        By default, Lumogis answers with an AI model on this computer, and nothing you ask leaves
        it.
      </p>
      <p className="m-0">
        You can also add an online AI, such as Claude or ChatGPT, in{" "}
        <strong>Settings → AI services</strong>. <strong>Settings → Online or local AI</strong>{" "}
        decides whether Lumogis may use it.
      </p>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          className="h-auto whitespace-normal py-2 text-left"
          onClick={() => onHandoff("/settings/ai-services")}
          disabled={busy}
        >
          Set up an online AI — this finishes the tour
        </Button>
      </div>
    </div>
  );
}

export function DoneStep({ secureAddressLine }: { secureAddressLine: boolean }): JSX.Element {
  return (
    <div className="flex flex-col gap-3">
      <p className="m-0">You&apos;re set.</p>
      <ModelDownloadStatus variant="line" announceReady />
      <p className="m-0">Help is in the menu, and the (i) on each page explains it.</p>
      {secureAddressLine ? (
        <p className="m-0 text-xs text-muted-foreground">
          Phones and the microphone need a secure address: turn it on in{" "}
          <strong>Settings → Home address</strong>. See the{" "}
          <a
            href={REMOTE_ACCESS_DOC_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="text-accent-text underline underline-offset-2"
          >
            remote access guide
          </a>{" "}
          for how it works and what to know about using Lumogis away from home.
        </p>
      ) : null}
    </div>
  );
}

// LUM-988 — "Use Lumogis on your phone". The tour variant never renders an input and writes
// nothing but the handoff's own tour completion.
export function PhoneStep({ busy, onHandoff }: TourStepProps): JSX.Element {
  return <PhoneAppBody variant="tour" busy={busy} onHandoff={onHandoff} />;
}

export function DoneWithoutLine(): JSX.Element {
  return <DoneStep secureAddressLine={false} />;
}

export function DoneWithLine(): JSX.Element {
  return <DoneStep secureAddressLine />;
}
