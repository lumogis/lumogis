// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// `lumogis_web_admin_shell` plan — refetch /auth/me on Settings navigation when
// data is older than 5s (stale-role hazard mitigation). Household pages live
// under /settings since LUM-993; /admin is kept for old links before they redirect.
import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useLocation } from "react-router-dom";

const ME_KEY = ["auth", "me"] as const;

export function AuthAdminRouteRefetch(): null {
  const loc = useLocation();
  const qc = useQueryClient();

  useEffect(() => {
    if (!loc.pathname.startsWith("/settings") && !loc.pathname.startsWith("/admin")) return;
    const st = qc.getQueryState(ME_KEY);
    const du = st?.dataUpdatedAt ?? 0;
    if (Date.now() - du <= 5000) return;
    void qc.invalidateQueries({ queryKey: ME_KEY, refetchType: "active" });
  }, [loc.pathname, qc]);

  return null;
}
