// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { useCallback, useMemo, type JSX } from "react";

import { INVITE_ONBOARDING_STORAGE_KEY, type InviteOnboardingHintStored } from "../../api/invites";
import { describeError } from "../../copy/errors";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorDetails } from "@/components/page/ErrorDetails";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { snoozeAfterTour } from "../../pwa/install/dismissal";
import { useInstallState } from "../../pwa/install/useInstallState";
import { OnboardingModal } from "./OnboardingModal";
import { useOnboardingStatus } from "./useOnboardingStatus";

function readInviteOnboardingHint(): InviteOnboardingHintStored | null {
  try {
    const raw = sessionStorage.getItem(INVITE_ONBOARDING_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as InviteOnboardingHintStored;
    if (typeof parsed.allows_shared !== "boolean") return null;
    return parsed;
  } catch {
    return null;
  }
}

export function OnboardingGate(): JSX.Element | null {
  const { client } = useAuth();
  const { query, completeOnboarding, completeError, clearCompleteError } = useOnboardingStatus(client);
  const inviteOnboarding = useMemo(() => readInviteOnboardingHint(), []);

  const { platform } = useInstallState();

  const onComplete = useCallback(async () => {
    await completeOnboarding();
    // LUM-988: not an "add to Home Screen" sheet right after the tour, on an iPhone browser.
    snoozeAfterTour(platform);
  }, [completeOnboarding, platform]);

  // describeError pretty-prints its details: describe once per error, not per render.
  const loadError = useMemo(
    () => (query.status === "error" ? describeError(query.error, { action: "load your setup steps" }) : null),
    [query.status, query.error],
  );

  if (query.status === "pending") {
    return null;
  }

  if (query.status === "error") {
    return (
      <Alert variant="destructive" className="rounded-none border-x-0 border-t-0">
        <AlertDescription className="flex flex-wrap items-center justify-center gap-2">
          <span>{loadError?.message}</span>
          <Button type="button" size="sm" variant="outline" onClick={() => void query.refetch()}>
            Retry
          </Button>
          <ErrorDetails details={loadError?.details} />
        </AlertDescription>
      </Alert>
    );
  }

  const completedAt = query.data?.completed_at;
  if (completedAt != null && completedAt !== "") {
    return null;
  }

  return (
    <OnboardingModal
      inviteOnboarding={inviteOnboarding}
      onComplete={onComplete}
      completeError={completeError}
      onClearCompleteError={clearCompleteError}
    />
  );
}
