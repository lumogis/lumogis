// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → AI models: the models on this computer (LUM-1061). Moved here from
// Health and backups (where it was a table read from stack status): rows now come
// from admin discovery `local`, each with its size, the memory it needs and a
// Fits / Tight / Too big badge from the server's `model_fit`. The search model
// (the "embedding" model) is not listed: it is not a model you chat with, and it
// stays on Diagnostics. Admins add from a short list of suggestions or by name,
// and remove. Members cannot call discovery: they see the models they can use,
// by name only.

import { useMutation, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import {
  deleteOllamaModel,
  fetchOllamaDiscovery,
  type OllamaDiscoveryResponse,
  type OllamaLocalModel,
} from "../../api/adminOllama";
import { MODELS_QUERY_KEY, type ModelsResponse } from "../../api/models";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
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
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { describeError, type DescribedError } from "../../copy/errors";
import { IS_STANDARD_LINE } from "../../copy/standardModel";
import { fitBadge, formatGB } from "./fitWords";
import { PullProgress } from "./PullProgress";
import { DISCOVERY_QUERY_KEY, type ModelPull } from "./useModelPull";

function modelBase(name: string | null | undefined): string {
  return name ? name.split(":")[0] : "";
}

function isSearchModel(name: string, embeddingModel: string | null | undefined): boolean {
  return Boolean(embeddingModel) && modelBase(name) === modelBase(embeddingModel);
}

const bareTag = (t: string): string => (t.endsWith(":latest") ? t.slice(0, -":latest".length) : t);

/** The name Lumogis gives an Ollama tag. */
function aliasOf(name: string, disc: OllamaDiscoveryResponse): string | undefined {
  return disc.alias_map[name] ?? disc.alias_map[bareTag(name)] ?? disc.alias_map[`${bareTag(name)}:latest`];
}

/** Background work runs on this model, so the server refuses to remove it. */
function isStandardModel(name: string, disc: OllamaDiscoveryResponse | undefined): boolean {
  const standard = disc?.standard?.model_id;
  return disc !== undefined && Boolean(standard) && aliasOf(name, disc) === standard;
}

/**
 * New chats start with this model now (discovery's `default_model`, fallback included).
 * The server clears a stored default on Remove; with none stored, new chats move to
 * the next model anyway, so the sentence holds either way.
 */
function isHouseholdDefault(name: string, disc: OllamaDiscoveryResponse | undefined): boolean {
  const def = disc?.default_model;
  if (!def) return false;
  return bareTag(def) === bareTag(name) || aliasOf(name, disc) === def;
}

function modelTitle(m: OllamaLocalModel): string {
  return m.display_name || m.name;
}

function FitBadge({ fit }: { fit: OllamaLocalModel["fit"] }): JSX.Element | null {
  const b = fitBadge(fit);
  return b ? <Badge variant={b.variant}>{b.text}</Badge> : null;
}

type LocalModelsProps = { isAdmin: true; pull: ModelPull } | { isAdmin: false; pull?: never };

/** `pull`: the page's shared download state. */
export function LocalModelsBlock(props: LocalModelsProps): JSX.Element {
  return props.isAdmin ? <AdminLocalModels pull={props.pull} /> : <MemberLocalModels />;
}

function MemberLocalModels(): JSX.Element {
  const { client } = useAuth();
  const q = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => client.getJson<ModelsResponse>("/api/v1/models"),
  });
  const local = (q.data?.models ?? []).filter((m) => m.is_local && m.enabled);
  return (
    <PageSection title="Models on this computer" description="Your household admin adds and removes models.">
      {q.isPending ? (
        <LoadingPlaceholder label="Loading the models…">
          <SkeletonText lines={2} />
        </LoadingPlaceholder>
      ) : local.length === 0 ? (
        <p className="m-0 text-sm text-muted-foreground">No models on this computer yet.</p>
      ) : (
        <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0">
          {local.map((m) => (
            <li key={m.id} className="py-2 text-sm font-medium">
              {m.label}
            </li>
          ))}
        </ul>
      )}
    </PageSection>
  );
}

function AdminLocalModels({ pull }: { pull: ModelPull }): JSX.Element {
  const { client } = useAuth();
  const [otherName, setOtherName] = useState("");
  const [deleteError, setDeleteError] = useState<DescribedError | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<OllamaLocalModel | null>(null);

  const discovery = useQuery({
    queryKey: DISCOVERY_QUERY_KEY,
    queryFn: () => fetchOllamaDiscovery(client),
    staleTime: 60_000,
  });

  const deleteM = useMutation({
    mutationFn: (name: string) => deleteOllamaModel(client, name),
    onSuccess: () => {
      setDeleteError(null);
      pull.clear();
      pull.refreshModels();
    },
    onError: (e) => {
      pull.clear();
      setDeleteError(describeError(e, { action: "remove that model", statuses: { 409: IS_STANDARD_LINE } }));
      // The standard may have changed in another window.
      pull.refreshModels();
    },
  });

  const startPull = (name: string): void => {
    setDeleteError(null);
    pull.start(name, "list");
  };

  // A download the standard model block started is shown there, not here.
  const mine = pull.owner !== "standard";
  const actionError = deleteError ?? (mine ? pull.error : null);
  const busy = deleteM.isPending || pull.busy;

  const disc = discovery.data;
  const discoveryError = useMemo(
    () =>
      discovery.isError && !discovery.isPending
        ? describeError(discovery.error, { action: "list the local AI models" })
        : null,
    [discovery.isError, discovery.isPending, discovery.error],
  );

  const rows = (disc?.local ?? []).filter((m) => !isSearchModel(m.name, disc?.embedding_model));
  const suggestions = disc?.suggestions ?? [];
  const other = otherName.trim();

  const deleteMessage = (m: OllamaLocalModel): string => {
    let msg = `Remove ${modelTitle(m)} from this computer? This frees disk space.`;
    if (isHouseholdDefault(m.name, disc)) msg += " New chats will then start with another model.";
    return msg;
  };

  return (
    <>
      {/* A named region, so a test can say "no error from the model actions" (LUM-792). */}
      <section aria-label="Local AI models">
        <PageSection
          title="Models on this computer"
          description="The AI models stored on this computer. A model needs memory while it answers; the badge says whether it fits this computer."
        >
          <ErrorAlert error={discoveryError} className="mb-3" />
          <ErrorAlert error={actionError} className="mb-3" />
          {mine && pull.warning ? (
            <p role="status" className="mb-3 text-sm text-destructive">
              {pull.warning}
            </p>
          ) : null}

          {mine && pull.job ? <PullProgress job={pull.job} /> : null}

          {discovery.isPending ? (
            <LoadingPlaceholder label="Loading the models…">
              <SkeletonText lines={3} />
            </LoadingPlaceholder>
          ) : rows.length === 0 && !discoveryError ? (
            <p className="m-0 text-sm text-muted-foreground">
              {/* Core says whether the standard model is installed only when Ollama answers. */}
              {disc?.standard?.gemma_installed == null
                ? "No models found on this computer. Lumogis's local AI may not be running."
                : "No chat models on this computer."}
            </p>
          ) : (
            <ul role="list" aria-label="Models on this computer" className="m-0 flex list-none flex-col divide-y divide-border p-0">
              {rows.map((m) => (
                <li key={m.name} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2.5">
                  <span className="flex min-w-0 flex-1 basis-48 flex-col">
                    <span className="text-sm font-medium break-words">
                      {modelTitle(m)}
                      {m.details?.parameter_size ? (
                        <span className="font-normal text-muted-foreground"> · {m.details.parameter_size}</span>
                      ) : null}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {`${formatGB(m.size)} on disk`}
                      {m.memory_needed_bytes ? ` · Needs about ${formatGB(m.memory_needed_bytes)} of memory` : ""}
                    </span>
                  </span>
                  <FitBadge fit={m.fit} />
                  {isStandardModel(m.name, disc) ? (
                    <span className="text-xs text-muted-foreground">{IS_STANDARD_LINE}</span>
                  ) : (
                    <Button
                      type="button"
                      variant="destructive"
                      size="sm"
                      aria-label={`Remove ${modelTitle(m)}`}
                      disabled={busy}
                      onClick={() => setConfirmDelete(m)}
                    >
                      Remove
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </PageSection>

        <PageSection title="Add a model" description="Downloading a model can take a while. You can keep using Lumogis meanwhile.">
          <ul role="list" aria-label="Models you can add" className="m-0 flex list-none flex-col divide-y divide-border p-0">
            {suggestions.map((s) => (
              <li key={s.name} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2.5">
                <span className="flex min-w-0 flex-1 basis-48 flex-col">
                  <span className="text-sm font-medium">{s.display_name}</span>
                  <span className="text-xs text-muted-foreground">
                    {`About ${formatGB(s.size_bytes)}. ${s.description}`}
                  </span>
                </span>
                <FitBadge fit={s.fit} />
                {s.installed ? (
                  <span className="text-sm text-muted-foreground">On this computer</span>
                ) : (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    aria-label={`Download ${s.display_name}`}
                    disabled={busy}
                    onClick={() => startPull(s.name)}
                  >
                    Download
                  </Button>
                )}
              </li>
            ))}
          </ul>
          <div className="mt-3 flex flex-wrap items-end gap-3">
            <div className="flex min-w-0 flex-1 basis-48 flex-col gap-1.5">
              <Label htmlFor="other-model-name">Other model</Label>
              <Input
                id="other-model-name"
                type="text"
                value={otherName}
                onChange={(e) => setOtherName(e.target.value)}
                placeholder="Its name, for example mistral:7b"
                disabled={busy}
              />
            </div>
            <Button type="button" disabled={!other || busy} onClick={() => startPull(other)}>
              Download
            </Button>
          </div>
          {other && isSearchModel(other, disc?.embedding_model) ? (
            <p className="mt-2 mb-0 text-sm text-destructive">
              Lumogis uses this model to search your documents. Downloading it again may rebuild the search index.
            </p>
          ) : null}
        </PageSection>
      </section>

      <AlertDialog open={confirmDelete !== null} onOpenChange={(open) => !open && setConfirmDelete(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Remove this model?</AlertDialogTitle>
            <AlertDialogDescription>{confirmDelete !== null ? deleteMessage(confirmDelete) : ""}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructiveSolid"
              onClick={() => {
                const m = confirmDelete;
                setConfirmDelete(null);
                if (m !== null) deleteM.mutate(m.name);
              }}
            >
              Remove model
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
