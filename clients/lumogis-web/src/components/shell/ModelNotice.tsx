// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085: the notice about the AI model at the top of the page (ShellBanners). Core decides who
// gets which (`model_notice` on the model list): "none" goes to a member with no chat model at
// all and can be dismissed in this browser; "slow" goes to admins only and stays.

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { fetchOllamaDiscovery } from "../../api/adminOllama";
import { MODELS_QUERY_KEY, type ModelsResponse } from "../../api/models";
import { useAuth } from "../../auth/AuthProvider";
import { GPU_SETUP_DOCS_URL } from "../../copy/docLinks";
import {
  AI_MODELS_LINK,
  NO_MODEL_ADMIN_TEXT,
  NO_MODEL_MEMBER_TEXT,
  NO_MODEL_TITLE,
  PRIVACY_LINK,
  SEE_NEEDS_LINK,
  SETUP_GUIDE_LINK,
  SLOW_TEXT,
  SLOW_TITLE,
  checkReasonLine,
} from "../../copy/standardModel";
import { DISCOVERY_QUERY_KEY } from "../../features/models/useModelPull";
import { Alert, AlertAction, AlertDescription, AlertTitle } from "../ui/alert";
import { Button } from "../ui/button";
import { throughShell } from "./plainClick";

export const NO_MODEL_NOTICE_DISMISS_KEY = "lumogis:no-model-notice-dismissed";

function wasDismissed(): boolean {
  try {
    return localStorage.getItem(NO_MODEL_NOTICE_DISMISS_KEY) === "1";
  } catch {
    return false;
  }
}

export function ModelNotice({ onNavigate }: { onNavigate?: (href: string) => void }): JSX.Element | null {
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

  if (!slow && (notice !== "none" || dismissed)) return null;
  const standard = discovery.data?.standard;
  const reason = slow && standard ? checkReasonLine(standard.check_reason, standard.memory_bytes) : null;
  const settingsLink = (text: string, to = "/settings/models"): JSX.Element => (
    <Link to={to} onClick={throughShell(to, onNavigate)}>
      {text}
    </Link>
  );

  let body: JSX.Element;
  if (slow) {
    body = (
      <>
        {[reason, SLOW_TEXT].filter(Boolean).join(" ")} {settingsLink(SEE_NEEDS_LINK)}
      </>
    );
  } else if (isAdmin) {
    body = (
      <>
        {NO_MODEL_ADMIN_TEXT} {settingsLink(AI_MODELS_LINK)}
        {" · "}
        {settingsLink(PRIVACY_LINK, "/settings/privacy")}
        {" · "}
        <a href={GPU_SETUP_DOCS_URL} target="_blank" rel="noopener noreferrer">
          {SETUP_GUIDE_LINK}
        </a>
      </>
    );
  } else {
    body = <>{NO_MODEL_MEMBER_TEXT}</>;
  }

  return (
    <aside aria-label="AI model" data-testid="lumogis-model-notice">
      {/* A notice, not an alarm: drop the Alert's role="alert". */}
      <Alert role={undefined} className="border-accent-text/30 bg-accent-soft/40">
        <AlertTitle>{slow ? SLOW_TITLE : NO_MODEL_TITLE}</AlertTitle>
        <AlertDescription className="text-foreground">{body}</AlertDescription>
        {slow ? null : (
          <AlertAction>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                try {
                  localStorage.setItem(NO_MODEL_NOTICE_DISMISS_KEY, "1");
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
