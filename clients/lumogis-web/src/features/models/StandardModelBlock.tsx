// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → AI models, admins (LUM-1085): the home's standard local model, what this computer
// can run, and the way to start or stop using it. Nothing is downloaded or switched by itself.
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
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../components/ui/alert-dialog";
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
  const [confirmStop, setConfirmStop] = useState(false);
  const discovery = useQuery({
    queryKey: DISCOVERY_QUERY_KEY,
    queryFn: () => fetchOllamaDiscovery(client),
    staleTime: 60_000,
  });

  const useM = useMutation({
    mutationFn: (model: copy.StandardModelId | null) => setStandardModel(client, model),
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
  const gemmaTag = Object.entries(discovery.data?.alias_map ?? {}).find(([, name]) => name === copy.GEMMA_MODEL_ID)?.[0];
  const mine = pull.owner === "standard";
  const busy = pull.busy || useM.isPending || defaultM.isPending;

  let action: JSX.Element | null = null;
  if (view.isGemma) {
    action = (
      <Button type="button" variant="outline" disabled={busy} onClick={() => setConfirmStop(true)}>
        {copy.STOP_BUTTON}
      </Button>
    );
  } else if (view.gemmaInstalled === null) {
    action = <p>{copy.UNREACHABLE_ERROR}</p>;
  } else if (view.gemmaInstalled) {
    action = (
      <Button type="button" disabled={busy} onClick={() => useM.mutate(copy.GEMMA_MODEL_ID)}>
        {copy.USE_STANDARD_BUTTON}
      </Button>
    );
  } else if (gemmaTag) {
    action = (
      <Button
        type="button"
        aria-label="Download Gemma 4 12B"
        disabled={busy}
        onClick={() => {
          setActionError(null);
          pull.start(gemmaTag, "standard");
        }}
      >
        {copy.DOWNLOAD_BUTTON}
      </Button>
    );
  }

  const needsList = (
    <ul className="m-0 list-disc pl-5">
      {copy.NEEDS_STANDARD.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );

  return (
    <PageSection title="Standard model">
      <div className="flex flex-col items-start gap-2 text-sm [&_p]:m-0">
        <p>{view.currentLine}</p>
        {view.chatLocalLine ? <p>{view.chatLocalLine}</p> : null}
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

        {view.isGemma ? null : <p>{copy.OFFER_TEXT}</p>}
        {view.checkLines.map((line) => (
          <p key={line} className="text-muted-foreground">
            {line}
          </p>
        ))}
        <p>
          {view.isGemma ? copy.STOP_TEXT : view.chatLocalLine ? copy.MAYBE_OFF_LINE : copy.OFF_WITHOUT_LINE}
        </p>
        {needsList}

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
        {action}
      </div>
      <AlertDialog open={confirmStop} onOpenChange={(open) => !open && setConfirmStop(false)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{copy.STOP_TITLE}</AlertDialogTitle>
            <AlertDialogDescription>{copy.STOP_CONFIRM}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                setConfirmStop(false);
                useM.mutate(null);
              }}
            >
              {copy.STOP_BUTTON}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </PageSection>
  );
}
