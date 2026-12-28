// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A member's own choice about health questions (LUM-1127), under the privacy level for members
// and admins. It means something only at "Online AI, cleaned", so it shows only there.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId } from "react";

import { notifySaved } from "@/copy/feedback";

import { fetchMePrivacyMode, patchMePrivacyMode } from "../../api/privacyMode";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { PageSection } from "../../components/page/PageSection";
import { Label } from "../../components/ui/label";
import { Switch } from "../../components/ui/switch";
import { describeError } from "../../copy/errors";

export function HealthOnlineChoice(): JSX.Element | null {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const id = useId();
  const q = useQuery({ queryKey: ["me", "privacy-mode"], queryFn: () => fetchMePrivacyMode(client) });
  const save = useMutation({
    mutationFn: (on: boolean) => patchMePrivacyMode(client, { health_online: on }),
    onSuccess: (data) => {
      notifySaved("privacy setting");
      queryClient.setQueryData(["me", "privacy-mode"], data);
    },
  });
  const now = q.data?.health_online;
  if (q.data?.privacy_effective !== "allow_cleaned" || now === undefined) return null;
  return (
    <PageSection title="Health questions" description="Only for you. Everyone in the household chooses for themselves.">
      <div className="flex min-h-11 items-center justify-between gap-4">
        <Label htmlFor={id} className="flex flex-col items-start gap-0.5 font-normal">
          <span>Health questions may go online</span>
          <span id={`${id}-about`} className="text-sm text-muted-foreground">
            Names and numbers are hidden and you read the text first. When this is off, health questions stay home.
          </span>
        </Label>
        <Switch
          id={id}
          aria-label="Health questions may go online"
          aria-describedby={`${id}-about`}
          checked={now}
          disabled={save.isPending}
          onCheckedChange={(on) => save.mutate(on)}
        />
      </div>
      <ErrorAlert
        error={save.isError ? describeError(save.error, { action: "save your privacy setting" }) : null}
        className="mt-3"
      />
    </PageSection>
  );
}
