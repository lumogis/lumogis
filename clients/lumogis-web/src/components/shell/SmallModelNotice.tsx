// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085: the notice about the AI model at the top of the page (ShellBanners). Core decides who
// gets which (`model_notice` on the model list): "small" goes to every member and can be dismissed
// in this browser; "slow" goes to admins only and stays.

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { fetchOllamaDiscovery } from "../../api/adminOllama";
import { MODELS_QUERY_KEY, type ModelsResponse } from "../../api/models";
import { useAuth } from "../../auth/AuthProvider";
import {
  SEE_NEEDS_LINK,
  SLOW_TEXT,
  SLOW_TITLE,
  SMALL_TEXT,
  SMALL_TITLE,
  checkReasonLine,
} from "../../copy/standardModel";
import { DISCOVERY_QUERY_KEY } from "../../features/models/useModelPull";
import { Alert, AlertAction, AlertDescription, AlertTitle } from "../ui/alert";
import { Button } from "../ui/button";

export const SMALL_MODEL_NOTICE_DISMISS_KEY = "lumogis:small-model-notice-dismissed";

function wasDismissed(): boolean {
  try {
    return localStorage.getItem(SMALL_MODEL_NOTICE_DISMISS_KEY) === "1";
  } catch {
    return false;
  }
}

export function SmallModelNotice(): JSX.Element | null {
  const { client, status, user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [dismissed, setDismissed] = useState(wasDismissed);
  const models = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => client.getJson<ModelsResponse>("/api/v1/models"),
    enabled: status === "authenticated",
    // On every page, and it rarely changes. A model switch invalidates the query.
    staleTime: 5 * 60_000,
    refetchOnWindowFocus: false,
  });
  const notice = models.data?.model_notice;
  const slow = notice === "slow" && isAdmin;
  // Only the admin discovery says why; asked for only when there is something to explain.
  const discovery = useQuery({
    queryKey: DISCOVERY_QUERY_KEY,
    queryFn: () => fetchOllamaDiscovery(client),
    staleTime: 60_000,
    enabled: slow,
  });

  if (!slow && (notice !== "small" || dismissed)) return null;
  const standard = discovery.data?.standard;
  const reason = slow && standard ? checkReasonLine(standard.check_reason, standard.memory_bytes) : null;

  return (
    <aside aria-label="AI model" data-testid="lumogis-model-notice">
      {/* A notice, not an alarm: drop the Alert's role="alert". */}
      <Alert role={undefined} className="border-accent-text/30 bg-accent-soft/40">
        <AlertTitle>{slow ? SLOW_TITLE : SMALL_TITLE}</AlertTitle>
        <AlertDescription className="text-foreground">
          {slow ? [reason, SLOW_TEXT].filter(Boolean).join(" ") : SMALL_TEXT}
          {isAdmin ? (
            <>
              {" "}
              <Link to="/settings/models">{SEE_NEEDS_LINK}</Link>
            </>
          ) : null}
        </AlertDescription>
        {slow ? null : (
          <AlertAction>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                try {
                  localStorage.setItem(SMALL_MODEL_NOTICE_DISMISS_KEY, "1");
                } catch {
                  /* storage blocked: hidden for this page view only */
                }
                setDismissed(true);
              }}
            >
              Dismiss
            </Button>
          </AlertAction>
        )}
      </Alert>
    </aside>
  );
}
