// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Your own online-or-local AI choice (a block of Settings → AI models since LUM-1061), on the shared components (LUM-993 plan B
// Pass 6): the household rule and your effective rule as facts, and one switch
// to keep your own AI local when the household would allow online.

import { notifySaved } from "@/copy/feedback";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";

import { fetchMePrivacyMode, patchMePrivacyMode } from "../../api/privacyMode";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection, Row } from "../../components/page/PageSection";
import { Label } from "../../components/ui/label";
import { Switch } from "../../components/ui/switch";
import { describeError } from "../../copy/errors";
import { privacyWords } from "../admin/privacyWords";

export function MePrivacyModeView(): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();

  const q = useQuery({
    queryKey: ["me", "privacy-mode"],
    queryFn: () => fetchMePrivacyMode(client),
  });

  const mutation = useMutation({
    mutationFn: (localOnly: boolean) =>
      patchMePrivacyMode(client, {
        user_restriction: localOnly ? "local_only" : "inherit",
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
      <LoadingPlaceholder label="Loading your privacy setting…" className="max-w-2xl">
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
  const furtherRestrict = data.user_restriction === "local_only";
  const canToggle =
    data.instance.privacy_effective === "allow_cloud" && !data.instance.privacy_mode_locked;

  return (
    <section>
      <PageSection
        title="Which AI may Lumogis use for you?"
        description="Your household decides whether online AI services may be used. You can keep your own AI local, but you cannot turn online AI on beyond what the household allows."
      >
        <dl className="m-0">
          <Row label="Household rule">{privacyWords(data.instance.privacy_effective)}</Row>
          <Row label="For you">{privacyWords(data.privacy_effective)}</Row>
        </dl>
        {canToggle ? (
          <div className="mt-4 flex items-start gap-3">
            <Switch
              id="me-privacy-local-only"
              checked={furtherRestrict}
              disabled={mutation.isPending}
              onCheckedChange={(c) => mutation.mutate(c)}
            />
            <Label htmlFor="me-privacy-local-only" className="font-normal">
              Keep my AI on this machine (local only)
            </Label>
          </div>
        ) : (
          <p className="m-0 mt-4 text-sm text-muted-foreground">
            {data.instance.privacy_mode_locked
              ? "Your household has locked Lumogis to local AI only."
              : "Your household uses local AI only, so online AI is not available to you."}
          </p>
        )}
        <ErrorAlert error={mutation.isError ? saveError : null} className="mt-3" />
      </PageSection>
    </section>
  );
}
