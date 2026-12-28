// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "New chats start with" (LUM-1061): the household default model. Admins pick it
// from the models they can use themselves (the same list their chat picker shows);
// members read it. Reads `GET /api/v1/models` under the shared `["models"]` key.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { MODELS_QUERY_KEY, setHouseholdDefaultModel, type ModelsResponse } from "../../api/models";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Label } from "../../components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../../components/ui/select";
import { describeError } from "../../copy/errors";
import { notifyDone, notifyError } from "../../copy/feedback";
import { pickStartModel } from "../chat/startModel";
import { DISCOVERY_QUERY_KEY } from "./useModelPull";

export const DEFAULT_MODEL_HELP =
  "New chat keeps the model of the chat you were in until you leave the chat page.";

const DEFAULT_MODEL_ERROR_CODES = {
  unknown_model: "That model is not on this computer any more.",
  model_disabled: "You can't use that model right now, so it can't be the default.",
} as const;

export function DefaultModelBlock({ isAdmin }: { isAdmin: boolean }): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const q = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => client.getJson<ModelsResponse>("/api/v1/models"),
  });

  const refresh = (): void => {
    void queryClient.invalidateQueries({ queryKey: MODELS_QUERY_KEY });
    // The standard model block says whether new chats start with that model.
    void queryClient.invalidateQueries({ queryKey: DISCOVERY_QUERY_KEY });
  };

  const saveM = useMutation({
    mutationFn: (modelId: string) => setHouseholdDefaultModel(client, modelId),
    onSuccess: (res) => {
      const label = q.data?.models.find((m) => m.id === res.default_model_id)?.label ?? res.default_model_id;
      notifyDone(`New chats now start with ${label}.`);
      refresh();
    },
    onError: (e) => {
      notifyError(describeError(e, { action: "save the default model", codes: DEFAULT_MODEL_ERROR_CODES }));
      refresh();
    },
  });

  let body: JSX.Element;
  if (q.isPending) {
    body = (
      <LoadingPlaceholder label="Loading the models…">
        <SkeletonText lines={2} />
      </LoadingPlaceholder>
    );
  } else if (q.isError) {
    body = (
      <ErrorState
        message={describeError(q.error, { action: "load the models" }).message}
        onRetry={() => void q.refetch()}
      />
    );
  } else {
    const models = q.data.models;
    const defaultId = q.data.default_model_id ?? null;
    const enabled = models.filter((m) => m.enabled);
    const chosen = defaultId ? models.find((m) => m.id === defaultId) : undefined;
    if (isAdmin) {
      // Unset (or a model no longer listed): show the model new chats actually start with.
      const value = chosen?.enabled ? chosen.id : (pickStartModel(models, null) ?? "");
      const notChosen = !chosen;
      body = (
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="household-default-model">New chats start with</Label>
          <Select
            value={value}
            onValueChange={(v) => {
              const next = String(v ?? "");
              if (next && (next !== defaultId || notChosen)) saveM.mutate(next);
            }}
            disabled={saveM.isPending || enabled.length === 0}
          >
            <SelectTrigger id="household-default-model" aria-label="New chats start with" className="w-full max-w-sm">
              <SelectValue>
                {(v: string) => {
                  const label = models.find((m) => m.id === v)?.label ?? v;
                  return notChosen && v ? `${label} (not chosen yet)` : label;
                }}
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              {enabled.map((m) => (
                <SelectItem key={m.id} value={m.id}>
                  {m.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {chosen && !chosen.enabled ? (
            <p className="m-0 text-sm text-muted-foreground">
              {`The household default is ${chosen.label}, which you can't use right now. Pick another to change it.`}
            </p>
          ) : null}
        </div>
      );
    } else {
      const startId = pickStartModel(models, defaultId);
      const shown = chosen ?? models.find((m) => m.id === startId);
      body = shown ? (
        <p className="m-0 text-sm">
          {`New chats start with ${shown.label}. You can pick another model in each chat.`}
          {!shown.enabled ? " It isn't available to you." : ""}
        </p>
      ) : (
        <p className="m-0 text-sm text-muted-foreground">No models are set up yet.</p>
      );
    }
  }

  return (
    <PageSection title="New chats" description={DEFAULT_MODEL_HELP}>
      {body}
    </PageSection>
  );
}
