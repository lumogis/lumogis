// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { notifyDone } from "@/copy/feedback";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ApiError } from "../../api/client";
import type { AuditListResponse } from "../../api/audit";
import { describeError, errorCodeOf, type DescribedError } from "../../copy/errors";
import { buildAuditStreamUrl, mergeAuditRows } from "../../api/audit";
import type { UserRow } from "../_shared/UserPicker";
import { AuditFilters } from "../audit/AuditFilters";
import { AuditTable } from "../audit/_shared/AuditTable";
import { useAuditLiveTail } from "../audit/useAuditLiveTail";

const REVERSE_CODES = {
  unknown_reverse_token:
    "Reverse token not found (it may have already been reversed, or it belongs to another user)",
  already_reversed: "Already reversed.",
  reverse_failed: "Reverse failed.",
} as const;

function shouldInvalidateAfterReverseError(e: unknown): boolean {
  if (!(e instanceof ApiError)) return false;
  const code = errorCodeOf(e);
  return (
    (e.status === 404 && code === "unknown_reverse_token") ||
    (e.status === 400 && code === "already_reversed")
  );
}

/** LUM-1038: another member's list leaves out where their chat answers were made. */
export function ChatRouteHiddenNote(): JSX.Element {
  return (
    <p data-testid="audit-chat-route-note" className="mb-4 text-sm text-muted-foreground">
      This list leaves out where this member&apos;s chat answers were made.{" "}
      <Link className="underline underline-offset-2" to="/settings/online?view=household">
        What went online
      </Link>{" "}
      shows how many went online. A download of this member&apos;s data still includes it.
    </p>
  );
}

export function AdminAuditView(): JSX.Element {
  const { client, tokens } = useAuth();
  const u = useUser();
  const isAdmin = u?.role === "admin";
  const qc = useQueryClient();
  const [asUser, setAsUser] = useState<string>("");
  const [limit, setLimit] = useState(50);
  const [connector, setConnector] = useState("");
  const [actionType, setActionType] = useState("");
  const [msg, setMsg] = useState<DescribedError | null>(null);
  const [liveEnabled, setLiveEnabled] = useState(false);
  const [expandedId, setExpandedId] = useState<number | null>(null);

  const auditUrl = useMemo(() => {
    const p = new URLSearchParams();
    p.set("limit", String(limit));
    if (connector.trim()) p.set("connector", connector.trim());
    if (actionType.trim()) p.set("action_type", actionType.trim());
    if (isAdmin && asUser) p.set("as_user", asUser);
    return `/api/v1/audit?${p.toString()}`;
  }, [limit, connector, actionType, asUser, isAdmin]);

  const listQ = useQuery({
    queryKey: ["admin", "audit", auditUrl],
    queryFn: () => client.getJson<AuditListResponse>(auditUrl),
  });

  const baseRows = useMemo(() => listQ.data?.audit ?? [], [listQ.data]);
  const sinceId = baseRows.reduce((max, row) => Math.max(max, row.id), 0);
  const streamUrl = useMemo(
    () =>
      buildAuditStreamUrl({
        sinceId,
        connector,
        actionType,
        asUser: isAdmin && asUser ? asUser : undefined,
      }),
    [sinceId, connector, actionType, asUser, isAdmin],
  );
  const liveRows = useAuditLiveTail({ enabled: liveEnabled, streamUrl, tokens });
  const displayRows = useMemo(() => mergeAuditRows(baseRows, liveRows), [baseRows, liveRows]);

  const revM = useMutation({
    mutationFn: (token: string) => client.postJson<Record<string, never>, { status: string }>(`/api/v1/audit/${encodeURIComponent(token)}/reverse`, {}),
    onSuccess: () => {
      setMsg(null);
      notifyDone("Reversed.");
      void qc.invalidateQueries({ queryKey: ["admin", "audit"] });
    },
    onError: (e) => {
      setMsg(describeError(e, { action: "reverse that action", codes: REVERSE_CODES }));
      if (shouldInvalidateAfterReverseError(e)) {
        void qc.invalidateQueries({ queryKey: ["admin", "audit"] });
      }
    },
  });

  const usersQ = useQuery({
    queryKey: ["admin", "users"],
    queryFn: () => client.getJson<UserRow[]>("/api/v1/admin/users"),
    enabled: isAdmin,
  });

  return (
    <section>
      <p className="mb-4 text-sm text-muted-foreground">
        Everything Lumogis did for the household. Reverse undoes an action where that is possible.
      </p>
      <ErrorAlert error={msg} className="mb-4" />
      {isAdmin && asUser && asUser !== u?.id ? <ChatRouteHiddenNote /> : null}
      <AuditFilters
        scope="household"
        liveEnabled={liveEnabled}
        onLiveChange={setLiveEnabled}
        onRefresh={() => void listQ.refetch()}
        limit={limit}
        onLimitChange={setLimit}
        connector={connector}
        onConnectorChange={setConnector}
        actionTypeFilter={actionType}
        onActionTypeFilterChange={setActionType}
        asUser={asUser}
        onAsUserChange={isAdmin ? setAsUser : undefined}
        users={usersQ.data}
        usersLoading={usersQ.isPending}
        usersError={usersQ.isError}
      />
      <AuditTable
        variant="admin"
        rows={displayRows}
        loading={listQ.isPending}
        error={listQ.isError}
        onRetry={() => void listQ.refetch()}
        expandedId={expandedId}
        onToggleExpand={(id) => setExpandedId((cur) => (cur === id ? null : id))}
        showReverse
        onReverse={(token) => {
          setMsg(null);
          revM.mutate(token);
        }}
      />
    </section>
  );
}
