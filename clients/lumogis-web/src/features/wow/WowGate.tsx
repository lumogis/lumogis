// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Renders guided first-query and entity-discovery cards on the chat surface (LUM-216).
//
// LUM-1009 D15 (amends LUM-993 plan Decision 8): the chips show whenever onboarding is done
// and they are not dismissed — with or without documents. The documents-based prompts and
// the entity card need entities and a library; otherwise three general starters show.
// A general starter does not use up the dismissal when it is sent, so asking a general
// question before the first upload does not hide the guided prompts that come later.

import { useCallback, useMemo, type JSX } from "react";

import { describeError } from "../../copy/errors";
import { useAuth } from "../../auth/AuthProvider";
import { GENERAL_STARTERS } from "../../copy/starters";
import { buildAskAboutQuery } from "./askAboutEntity";
import { EntityDiscoveryCard } from "./EntityDiscoveryCard";
import { GuidedFirstQueryCard } from "./GuidedFirstQueryCard";
import { GUIDED_PROMPTS } from "./guidedPrompts";
import { useWowReadinessSseInvalidation } from "./useWowReadinessSse";
import { useWowState } from "./useWowState";
import { ErrorDetails } from "../../components/page/ErrorDetails";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";

export interface WowGateProps {
  /** True when the library has no documents: the document-based prompts would have nothing to read. */
  libraryEmpty?: boolean;
  onPrefillComposer: (text: string, options?: { wowDismissOnSend?: boolean }) => void;
}

export function WowGate({ libraryEmpty = false, onPrefillComposer }: WowGateProps): JSX.Element | null {
  const { client, tokens } = useAuth();
  const { query, dismissWow, dismissError, isDismissing } = useWowState(client);
  useWowReadinessSseInvalidation(tokens, query.data?.entities_ready);

  const handleDismiss = useCallback(async () => {
    await dismissWow();
  }, [dismissWow]);

  const handlePickPrompt = useCallback(
    (prompt: string) => {
      onPrefillComposer(prompt, { wowDismissOnSend: true });
    },
    [onPrefillComposer],
  );

  const handlePickGeneral = useCallback(
    (prompt: string) => {
      onPrefillComposer(prompt, { wowDismissOnSend: false });
    },
    [onPrefillComposer],
  );

  const handleTypeOwn = useCallback(() => {
    onPrefillComposer("", { wowDismissOnSend: false });
  }, [onPrefillComposer]);

  const handleAskAbout = useCallback(
    (name: string) => {
      onPrefillComposer(buildAskAboutQuery(name), { wowDismissOnSend: true });
    },
    [onPrefillComposer],
  );

  // describeError pretty-prints its details: describe once per error, not per render.
  const loadError = useMemo(
    () => (query.status === "error" ? describeError(query.error, { action: "load suggestions" }) : null),
    [query.status, query.error],
  );

  if (query.status === "pending") {
    return null;
  }

  if (query.status === "error") {
    return (
      <Alert variant="destructive" data-testid="wow-gate-error">
        <AlertDescription>
          {loadError?.message}{" "}
          <Button variant="link" size="xs" className="h-auto p-0" onClick={() => void query.refetch()}>
            Retry
          </Button>
          <ErrorDetails details={loadError?.details} />
        </AlertDescription>
      </Alert>
    );
  }

  const data = query.data;
  if (data === undefined) {
    return null;
  }

  const onboardingDone =
    data.onboarding_completed_at != null && data.onboarding_completed_at !== "";
  const notDismissed = data.wow_dismissed_at == null || data.wow_dismissed_at === "";
  if (!onboardingDone || !notDismissed) {
    return null;
  }
  const guided = data.entities_ready && !libraryEmpty;

  return (
    <div className="flex flex-col gap-4" data-testid="wow-gate">
      {dismissError !== null && (
        <p role="alert" className="m-0 text-xs text-destructive">
          {dismissError}
        </p>
      )}
      <GuidedFirstQueryCard
        prompts={guided ? GUIDED_PROMPTS : GENERAL_STARTERS}
        onPickPrompt={guided ? handlePickPrompt : handlePickGeneral}
        onTypeOwn={handleTypeOwn}
        onDismiss={handleDismiss}
        isDismissing={isDismissing}
      />
      {guided && data.top_entities.length > 0 && (
        <EntityDiscoveryCard
          entities={data.top_entities}
          onAskAbout={handleAskAbout}
          onDismiss={handleDismiss}
          isDismissing={isDismissing}
        />
      )}
    </div>
  );
}
