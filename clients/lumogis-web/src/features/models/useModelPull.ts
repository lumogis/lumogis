// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Downloading a model with progress (LUM-1061), shared by the model list and the standard model
// block (LUM-1085). One instance per page: `owner` says which of the two shows progress and errors.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import {
  fetchActiveOllamaPullJob,
  fetchOllamaPullJob,
  startOllamaPull,
  type OllamaPullJob,
} from "../../api/adminOllama";
import { MODELS_QUERY_KEY } from "../../api/models";
import { useAuth } from "../../auth/AuthProvider";
import { describeError, type DescribedError } from "../../copy/errors";

export const DISCOVERY_QUERY_KEY = ["admin", "ollama-discovery"] as const;

/** `null`: a download found running when the page opened; the model list shows it. */
export type PullOwner = "list" | "standard" | null;

export interface ModelPull {
  owner: PullOwner;
  start: (name: string, owner: PullOwner) => void;
  /** The job while it runs. */
  job: OllamaPullJob | null;
  busy: boolean;
  error: DescribedError | null;
  warning: string | null;
  clear: () => void;
  refreshModels: () => void;
}

export function useModelPull(): ModelPull {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [owner, setOwner] = useState<PullOwner>(null);
  const [error, setError] = useState<DescribedError | null>(null);
  const [warning, setWarning] = useState<string | null>(null);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const terminalHandledRef = useRef<string | null>(null);

  const refreshModels = (): void => {
    void queryClient.invalidateQueries({ queryKey: ["admin", "stack-status"] });
    void queryClient.invalidateQueries({ queryKey: DISCOVERY_QUERY_KEY });
    // The chat picker and "New chats start with" list the same models.
    void queryClient.invalidateQueries({ queryKey: MODELS_QUERY_KEY });
  };

  const activePullOnMount = useQuery({
    queryKey: ["admin", "ollama-pull-active"],
    queryFn: () => fetchActiveOllamaPullJob(client),
    staleTime: 0,
  });

  useEffect(() => {
    const job = activePullOnMount.data?.job;
    if (job && (job.status === "pending" || job.status === "running")) {
      setActiveJobId(job.job_id);
    }
  }, [activePullOnMount.data]);

  const pullJobQuery = useQuery({
    queryKey: ["admin", "ollama-pull-job", activeJobId],
    queryFn: () => fetchOllamaPullJob(client, activeJobId!),
    enabled: activeJobId != null,
    refetchInterval: (query) => {
      const s = query.state.data?.status;
      return s === "pending" || s === "running" ? 1500 : false;
    },
    refetchIntervalInBackground: true,
  });

  useEffect(() => {
    const job = pullJobQuery.data;
    if (!job) return;
    if (job.status !== "succeeded" && job.status !== "failed") return;
    if (terminalHandledRef.current === job.job_id) return;
    terminalHandledRef.current = job.job_id;
    if (job.status === "succeeded") {
      setError(null);
      setWarning(job.qdrant_init_warning?.trim() || null);
      refreshModels();
      setActiveJobId(null);
      return;
    }
    setWarning(null);
    // The job's own failure text is server text: admins get it under the plain sentence.
    setError({
      message: "Lumogis couldn't download that model. Try again.",
      details: job.error_message?.trim() || null,
      code: null,
      status: null,
    });
    setActiveJobId(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- refreshModels only invalidates queries
  }, [pullJobQuery.data, queryClient]);

  const pullM = useMutation({
    mutationFn: (name: string) => startOllamaPull(client, name),
    onMutate: () => {
      setWarning(null);
      terminalHandledRef.current = null;
    },
    onSuccess: (data) => {
      setError(null);
      setActiveJobId(data.job_id);
    },
    onError: (e) => {
      setWarning(null);
      setError(
        describeError(e, {
          action: "download that model",
          statuses: { 409: "A model is already downloading. Wait for it to finish, then try again." },
        }),
      );
    },
  });

  const data = pullJobQuery.data;
  const inFlight =
    data?.status === "pending" ||
    data?.status === "running" ||
    (activeJobId != null && pullJobQuery.isPending);

  return {
    owner,
    start: (name, by) => {
      setOwner(by);
      pullM.mutate(name);
    },
    job: inFlight ? (data ?? null) : null,
    busy: pullM.isPending || inFlight,
    error,
    warning,
    clear: () => {
      setError(null);
      setWarning(null);
    },
    refreshModels,
  };
}
