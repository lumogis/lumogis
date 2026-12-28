// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → AI models, admins (LUM-1085): the home's standard local model, what this computer
// can run, and the way from one model to the other. Nothing is downloaded or switched by itself.
// Words: copy/standardModel.ts.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  fetchOllamaDiscovery,
  setStandardModel,
  type OllamaDiscoveryResponse,
} from "../../api/adminOllama";
import { setHouseholdDefaultModel } from "../../api/models";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { describeError, type DescribedError } from "../../copy/errors";
import * as copy from "../../copy/standardModel";
import { PullProgress } from "./PullProgress";
import { DISCOVERY_QUERY_KEY, type ModelPull } from "./useModelPull";

export function StandardModelBlock({ pull }: { pull: ModelPull }): JSX.Element | null {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [actionError, setActionError] = useState<DescribedError | null>(null);
  const [switchedToGemma, setSwitchedToGemma] = useState(false);
  const discovery = useQuery({
    queryKey: DISCOVERY_QUERY_KEY,
    queryFn: () => fetchOllamaDiscovery(client),
    staleTime: 60_000,
  });

  const useM = useMutation({
    mutationFn: (model: copy.StandardModelId) => setStandardModel(client, model),
    onMutate: () => {
      setActionError(null);
      pull.clear();
      setSwitchedToGemma(false);
    },
    onSuccess: (standard) => {
      // Show the new state at once; the refresh below confirms it.
      queryClient.setQueryData<OllamaDiscoveryResponse>(DISCOVERY_QUERY_KEY, (old) =>
        old ? { ...old, standard } : old,
      );
      setSwitchedToGemma(standard.model_id === copy.GEMMA_MODEL_ID);
      pull.refreshModels();
    },
    onError: (e) => {
      setActionError(
        describeError(e, {
          action: "change the standard model",
          statuses: { 409: copy.NOT_INSTALLED_ERROR, 503: copy.UNREACHABLE_ERROR },
        }),
      );
      pull.refreshModels();
    },
  });

  const defaultM = useMutation({
    mutationFn: () => setHouseholdDefaultModel(client, copy.GEMMA_MODEL_ID),
    onMutate: () => setActionError(null),
    onSuccess: () => pull.refreshModels(),
    onError: (e) => setActionError(describeError(e, { action: "save the default model" })),
  });

  const standard = discovery.data?.standard;
  // The model list below reports a failed load.
  if (!standard) return null;
  const view = copy.describeStandardModel(standard);
  // Discovery maps each Ollama tag to the name Lumogis gives it.
  const targetTag = Object.entries(discovery.data?.alias_map ?? {}).find(([, name]) => name === view.target)?.[0];
  const mine = pull.owner === "standard";
  const busy = pull.busy || useM.isPending || defaultM.isPending;
  const smallTarget = view.target === copy.SMALL_MODEL_ID;

  let action: JSX.Element | null = null;
  if (view.targetInstalled === true) {
    action = (
      <Button type="button" variant={smallTarget ? "outline" : "default"} disabled={busy} onClick={() => useM.mutate(view.target)}>
        {smallTarget ? copy.USE_SMALL_BUTTON : copy.USE_STANDARD_BUTTON}
      </Button>
    );
  } else if (view.targetInstalled === false && targetTag) {
    action = (
      <Button
        type="button"
        variant={smallTarget ? "outline" : "default"}
        aria-label={smallTarget ? "Download the small model" : "Download Gemma 4 12B"}
        disabled={busy}
        onClick={() => {
          setActionError(null);
          pull.start(targetTag, "standard");
        }}
      >
        {copy.DOWNLOAD_BUTTON}
      </Button>
    );
  }

  return (
    <PageSection title="Standard model">
      <div className="flex flex-col items-start gap-2 text-sm [&_p]:m-0">
        <p>{view.currentLine}</p>
        {view.showSmallLine ? (
          <p>
            <strong>{copy.SMALL_TITLE}.</strong> {copy.SMALL_TEXT}
          </p>
        ) : null}
        {view.slowLines.map((line) => (
          <p key={line} className="text-destructive">
            {line}
          </p>
        ))}
        {view.cardLine ? <p className="text-destructive">{view.cardLine}</p> : null}

        <div role="status" className="flex flex-col gap-2 empty:hidden">
          {switchedToGemma && view.isGemma ? (
            <p>
              {copy.BACKGROUND_LINE}
              {view.chatDefault ? "" : ` ${copy.AUTO_TOO_LINE}`}
            </p>
          ) : null}
        </div>
        {view.chatDefault ? (
          <>
            <p>{copy.stillDefaultLine(view.chatDefault)}</p>
            <Button type="button" disabled={busy} onClick={() => defaultM.mutate()}>
              {copy.THERE_TOO_BUTTON}
            </Button>
          </>
        ) : null}

        {view.isGemma ? <p>{copy.BACK_TEXT}</p> : <p>{copy.OFFER_TEXT}</p>}
        {view.checkLines.map((line) => (
          <p key={line} className="text-muted-foreground">
            {line}
          </p>
        ))}

        <ErrorAlert error={actionError ?? (mine ? pull.error : null)} />
        {mine && pull.warning ? (
          <p role="status" className="text-destructive">
            {pull.warning}
          </p>
        ) : null}
        {mine && pull.job ? (
          <div className="w-full">
            <PullProgress job={pull.job} />
          </div>
        ) : null}
        {view.targetInstalled === null ? <p>{copy.UNREACHABLE_ERROR}</p> : action}
        {smallTarget && view.targetInstalled === false ? (
          <p className="text-muted-foreground">{copy.SMALL_SIZE_LINE}</p>
        ) : null}
      </div>
    </PageSection>
  );
}
