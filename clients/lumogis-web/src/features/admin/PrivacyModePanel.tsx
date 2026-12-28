// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The household privacy level (Settings → Privacy since LUM-1092): one radio group of the
// levels Core offers, what each allows, and the line naming what the levels do not cover.
// LUM-1125: a household that already allows online AI is offered the cleaned level once, and
// an admin who came here to turn online AI on finds the cleaned level selected (not saved) when
// the text cleaner is on.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { notifySaved } from "@/copy/feedback";

import {
  type AdminSettingsPrivacy,
  type InstancePrivacyMode,
  putAdminPrivacySettings,
} from "../../api/privacyMode";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { PageSection } from "../../components/page/PageSection";
import { Alert, AlertDescription, AlertTitle } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { Label } from "../../components/ui/label";
import { RadioGroup, RadioGroupItem } from "../../components/ui/radio-group";
import { ONLINE_CLEANED_DOCS_URL } from "../../copy/docLinks";
import { describeError, type DescribedError } from "../../copy/errors";
import { DEFAULT_PRIVACY_CHOICES, PRIVACY_LEVELS, PRIVACY_NOT_COVERED } from "./privacyWords";

interface Props {
  initial: AdminSettingsPrivacy;
  /** The admin followed a link that turns online AI on. */
  turnOnlineAiOn?: boolean;
}

function startingLevel(initial: AdminSettingsPrivacy, turnOnlineAiOn: boolean): InstancePrivacyMode {
  const offline = initial.privacy_mode === "local_only" || initial.privacy_mode === "allow_lookups";
  // Only with the text cleaner on: without it nothing can go online at this level.
  return turnOnlineAiOn && offline && initial.privacy_text_cleaner === "on" && initial.privacy_choices?.includes("allow_cleaned")
    ? "allow_cleaned"
    : initial.privacy_mode;
}

/** Why nothing can go online at the cleaned level yet. */
function CleanerNote({ state }: { state: AdminSettingsPrivacy["privacy_text_cleaner"] }): JSX.Element | null {
  if (state === "low_memory") {
    return (
      <p className="m-0 text-sm text-warning" data-testid="cleaner-note">
        This computer has too little memory for the text cleaner, so no question can go online this way.
      </p>
    );
  }
  if (state !== "off") return null;
  return (
    <p className="m-0 text-sm text-warning" data-testid="cleaner-note">
      The text cleaner is off, so no question can go online this way yet. Turn it on in{" "}
      <Link className="underline underline-offset-2" to="/settings/text-cleaner">
        Text cleaner
      </Link>
      .
    </p>
  );
}

export function PrivacyModePanel({ initial, turnOnlineAiOn = false }: Props): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<InstancePrivacyMode>(() => startingLevel(initial, turnOnlineAiOn));
  const [error, setError] = useState<DescribedError | null>(null);

  const mutation = useMutation({
    mutationFn: (level: InstancePrivacyMode) => putAdminPrivacySettings(client, { privacy_mode: level }),
    onSuccess: (data, level) => {
      setError(null);
      setMode(level);
      notifySaved();
      // PUT /settings returns the full freshly-persisted settings (same builder
      // as GET) — seed AdminPrivacyModeView's query directly instead of invalidating.
      queryClient.setQueryData(["admin", "settings", "privacy"], data);
      // LUM-881: the model-picker hint reads the caller's own view of the policy.
      void queryClient.invalidateQueries({ queryKey: ["me", "privacy-mode"] });
    },
    onError: (e) => setError(describeError(e, { action: "save the privacy settings" })),
  });

  const choices = initial.privacy_choices ?? DEFAULT_PRIVACY_CHOICES;
  const levels = PRIVACY_LEVELS.filter((level) => choices.includes(level.value));

  return (
    <div>
      {initial.privacy_cleaned_offer ? (
        <Alert role="note" className="mb-4" data-testid="cleaned-level-offer">
          <AlertTitle>New: online AI with names and numbers hidden</AlertTitle>
          <AlertDescription>
            <p className="m-0">
              Your household allows online AI. You can now have the names and numbers that Lumogis finds hidden first,
              and each question approved by the person who asks it. Questions nobody checked then no longer go online.
              Nothing changes unless you choose it.
            </p>
            {initial.privacy_text_cleaner === "off" ? (
              <p className="m-0 mt-2">
                It needs the text cleaner, which is off. Until it is on, no question goes online at that level.
              </p>
            ) : null}
            <div className="mt-3 flex flex-wrap gap-2">
              <Button type="button" disabled={mutation.isPending} onClick={() => mutation.mutate("allow_cleaned")}>
                Use Online AI, cleaned
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={mutation.isPending}
                onClick={() => mutation.mutate("allow_cloud")}
              >
                Keep Online AI allowed
              </Button>
            </div>
          </AlertDescription>
        </Alert>
      ) : null}
      {/* No heading of its own: the Settings frame's <h1> titles the page; the
          section below is titled by what it decides. */}
      <PageSection
        title="Privacy level"
        description="How much may leave this computer when people use Lumogis. Members can choose a stricter level for themselves."
        info={`This is a rule inside Lumogis, not a network block. Below ${choices.includes("allow_cleaned") ? "Online AI, cleaned" : "Online AI allowed"}, online models are hidden and cannot be used; chat falls back to your local model and tells you so.`}
      >
        <RadioGroup
          aria-label="Household privacy level"
          value={mode}
          onValueChange={(v) => setMode(v as InstancePrivacyMode)}
          className="gap-3"
        >
          {levels.map((level) => (
            <div key={level.value} className="flex items-start gap-2">
              <RadioGroupItem id={`privacy-level-${level.value}`} value={level.value} className="mt-1" />
              <div className="flex flex-col gap-0.5">
                <Label htmlFor={`privacy-level-${level.value}`} className="flex flex-col items-start gap-0.5 font-normal">
                  <span>{level.label}</span>
                  <span className="text-sm text-muted-foreground">{level.description}</span>
                </Label>
                {level.value === "allow_cleaned" ? <CleanerNote state={initial.privacy_text_cleaner} /> : null}
              </div>
            </div>
          ))}
        </RadioGroup>

        {choices.includes("allow_cleaned") ? (
          <p className="m-0 mt-4 text-sm">
            <a className="underline underline-offset-2" href={ONLINE_CLEANED_DOCS_URL} target="_blank" rel="noreferrer">
              What is hidden, and what hiding can&apos;t do
            </a>
          </p>
        ) : null}
        <p className="m-0 mt-4 text-sm text-muted-foreground">{PRIVACY_NOT_COVERED}</p>

        <ErrorAlert error={error} className="mt-3" />
        <div className="mt-4">
          <Button type="button" disabled={mutation.isPending} onClick={() => mutation.mutate(mode)}>
            Save privacy settings
          </Button>
        </div>
      </PageSection>
    </div>
  );
}
