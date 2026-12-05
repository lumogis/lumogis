// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// React Query hook for /api/v1/me/wow-state (LUM-216).

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo } from "react";

import type { ApiClient } from "../../api/client";
import {
  getMeWowState,
  patchMeWowDismissed,
  type MeWowStateResponse,
} from "../../api/meWow";
import { describeError } from "../../copy/errors";

export function useWowState(client: ApiClient) {
  const qc = useQueryClient();

  const query = useQuery({
    queryKey: ["me", "wow-state"] as const,
    queryFn: () => getMeWowState(client),
    staleTime: 30_000,
    refetchInterval: (q) => (q.state.data?.entities_ready ? false : 4000),
  });

  const dismissMutation = useMutation({
    mutationFn: () => patchMeWowDismissed(client),
    retry: false,
    onSuccess: (data: MeWowStateResponse) => {
      qc.setQueryData(["me", "wow-state"], data);
    },
  });

  const dismissWow = useCallback(async () => {
    await dismissMutation.mutateAsync();
  }, [dismissMutation]);

  // describeError pretty-prints its details: describe once per error, not per render.
  const dismissError = useMemo(
    () => (dismissMutation.error ? describeError(dismissMutation.error, { action: "dismiss this" }).message : null),
    [dismissMutation.error],
  );

  return {
    query,
    dismissWow,
    dismissError,
    isDismissing: dismissMutation.isPending,
  };
}
