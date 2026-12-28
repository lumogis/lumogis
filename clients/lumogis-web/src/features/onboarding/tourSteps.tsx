// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

// LUM-1009 — the tour, as ONE step list. `tourSteps(invite)` is the only place that knows the
// steps and their order; the modal derives its title, count and body from it (it used to hold
// two index-based switches that had to be kept in step by hand). LUM-988 added the phone step
// ("Use Lumogis on your phone", before Done) unless this device already runs Lumogis as an
// installed phone app. The tour writes nothing but its own completion (ADR 221): no address,
// token or setting is asked for. The step bodies are components, in TourStepBodies.tsx.

import { type JSX } from "react";

import type { InviteOnboardingHintStored } from "../../api/invites";
import { INSTALL_COPY } from "../../copy/install";
import { detectPlatform, phoneSurfacesUseful, type Platform } from "../../pwa/install/platform";
import {
  AiStep,
  DoneWithLine,
  DoneWithoutLine,
  FirstDocumentStep,
  HouseholdStep,
  PhoneStep,
  WelcomeStep,
} from "./TourStepBodies";

export type HandoffTarget = "/documents" | "/settings/privacy" | "/settings/phone";

export interface TourStepProps {
  /** True while the completion PATCH is in flight — handoff buttons join the disabled set. */
  busy: boolean;
  onHandoff: (to: HandoffTarget) => void;
}

export interface TourStep {
  key: string;
  /** Dialog title for this step. */
  label: string;
  Body: (props: TourStepProps) => JSX.Element;
}

const WELCOME: TourStep = { key: "welcome", label: "Welcome", Body: WelcomeStep };
const FIRST_DOCUMENT: TourStep = {
  key: "firstDocument",
  label: "Add a first document",
  Body: FirstDocumentStep,
};
const AI: TourStep = { key: "ai", label: "Local or online AI", Body: AiStep };
// The step Bodies are module-level components (TourStepBodies.tsx), not inline arrows: an inline Body
// gets a new identity whenever the list is rebuilt, which would remount the step (the code flickers,
// the address is resolved again, focus is lost). With no phone step, Done keeps its secure-address
// sentence (the microphone still needs it).
const PHONE: TourStep = { key: "phone", label: INSTALL_COPY.tourLabel, Body: PhoneStep };
const DONE: TourStep = { key: "done", label: "Done", Body: DoneWithoutLine };
const DONE_WITH_LINE: TourStep = { key: "done", label: "Done", Body: DoneWithLine };

export interface TourOptions {
  /** The device, frozen by the modal when the tour opens (R13). Default: detected now. */
  platform: Platform;
}

/** The tour's steps, in order. Members who joined by an invite get "Your household" first. */
export function tourSteps(
  invite: InviteOnboardingHintStored | null,
  opts: TourOptions = { platform: detectPlatform() },
): TourStep[] {
  const steps = phoneSurfacesUseful(opts.platform)
    ? [WELCOME, FIRST_DOCUMENT, AI, PHONE, DONE]
    : [WELCOME, FIRST_DOCUMENT, AI, DONE_WITH_LINE];
  if (!invite) return steps;
  return [
    {
      key: "household",
      label: "Your household",
      Body: () => <HouseholdStep allowsShared={invite.allows_shared} />,
    },
    ...steps,
  ];
}
