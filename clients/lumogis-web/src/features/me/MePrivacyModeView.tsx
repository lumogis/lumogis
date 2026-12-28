// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Your own privacy level (Settings → Privacy since LUM-1092): the household's level and
// yours as facts, and a choice among the levels at or below the household's.

import { notifySaved } from "@/copy/feedback";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";

import {
  type InstancePrivacyMode,
  fetchMePrivacyMode,
  patchMePrivacyMode,
} from "../../api/privacyMode";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection, Row } from "../../components/page/PageSection";
import { Label } from "../../components/ui/label";
import { RadioGroup, RadioGroupItem } from "../../components/ui/radio-group";
import { describeError } from "../../copy/errors";
import {
  LOCAL_ONLY_SENTENCE,
  PRIVACY_LEVELS,
  PRIVACY_NOT_COVERED,
  privacyWords,
} from "../admin/privacyWords";

export function MePrivacyModeView(): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();

  const q = useQuery({
    queryKey: ["me", "privacy-mode"],
    queryFn: () => fetchMePrivacyMode(client),
  });

  const mutation = useMutation({
    // Only the top level means "no limit of my own" (inherit). Any lower level is stored as
    // an explicit choice, so a later household raise never loosens a member who chose it.
    mutationFn: (level: InstancePrivacyMode) =>
      patchMePrivacyMode(client, {
        user_restriction: level === "allow_cloud" ? "inherit" : level,
      }),
    onSuccess: () => {
      notifySaved("privacy setting");
      void queryClient.invalidateQueries({ queryKey: ["me", "privacy-mode"] });
    },
  });

  const loadError = useMemo(
    () => (q.error ? describeError(q.error, { action: "load your privacy setting" }) : null),
    [q.error],
  );
  const saveError = useMemo(
    () => (mutation.error ? describeError(mutation.error, { action: "save your privacy setting" }) : null),
    [mutation.error],
  );

  if (q.isLoading) {
    return (
      <LoadingPlaceholder label="Loading your privacy setting…">
        <SkeletonText lines={3} />
      </LoadingPlaceholder>
    );
  }
  if (q.isError) {
    return (
      <ErrorState
        message={loadError?.message ?? "Lumogis couldn't load your privacy setting."}
        details={loadError?.details}
        onRetry={() => void q.refetch()}
      />
    );
  }

  const data = q.data!;
  const levels = PRIVACY_LEVELS.filter((l) => data.choices.includes(l.value));

  return (
    <section>
      <PageSection
        title="Your privacy level"
        description="The household's level is the most you can use. You can choose a stricter level for yourself."
      >
        <dl className="m-0">
          <Row label="Household level">{privacyWords(data.instance.privacy_effective)}</Row>
          <Row label="For you">{privacyWords(data.privacy_effective)}</Row>
        </dl>
        {data.choices.length > 1 ? (
          <RadioGroup
            aria-label="Your privacy level"
            value={data.privacy_effective}
            onValueChange={(v) => mutation.mutate(v as InstancePrivacyMode)}
            disabled={mutation.isPending}
            className="mt-4 gap-3"
          >
            {levels.map((level) => (
              <div key={level.value} className="flex items-start gap-2">
                <RadioGroupItem id={`me-privacy-level-${level.value}`} value={level.value} className="mt-1" />
                <Label htmlFor={`me-privacy-level-${level.value}`} className="flex flex-col items-start gap-0.5 font-normal">
                  <span>{level.label}</span>
                  <span className="text-sm text-muted-foreground">{level.description}</span>
                </Label>
              </div>
            ))}
          </RadioGroup>
        ) : (
          <p className="m-0 mt-4 text-sm text-muted-foreground">{LOCAL_ONLY_SENTENCE}</p>
        )}
        <p className="m-0 mt-4 text-sm text-muted-foreground">{PRIVACY_NOT_COVERED}</p>
        <ErrorAlert error={mutation.isError ? saveError : null} className="mt-3" />
      </PageSection>
    </section>
  );
}
