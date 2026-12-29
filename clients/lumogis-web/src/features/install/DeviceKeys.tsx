// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-978 / LUM-1210 — the keys one kind of device holds (phones, browsers): listed with their last
// use, made, and ended. The keys of connected AI apps are on their own page.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type JSX, type ReactNode } from "react";

import { EmptyState } from "@/components/page/EmptyState";
import { ErrorAlert } from "@/components/page/ErrorAlert";
import { ErrorState } from "@/components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { PageSection } from "@/components/page/PageSection";
import { RowActions } from "@/components/page/RowActions";
import { useConfirm } from "@/components/page/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { McpTokenRow } from "../../api/mcpTokens";
import { useAuth } from "../../auth/AuthProvider";
import { describeError } from "../../copy/errors";
import { notifyDone } from "../../copy/feedback";
import { formatDateTime } from "../../util/formatTimestamp";
import { CopyOnceModal } from "../_shared/CopyOnceModal";

const TOKENS_URL = "/api/v1/me/mcp-tokens";
const TOKENS_KEY = ["mcp", "me"];

export interface DeviceKeysCopy {
  title: string;
  description: string;
  empty: string;
  emptyHelp: string;
  nameLabel: string;
  namePlaceholder: string;
  create: string;
  created: string;
  revoke: string;
  revokeHelp: string;
  revoked: string;
  loading: string;
  neverUsed: string;
  /** Finishes "Couldn't …". */
  doing: { create: string; revoke: string; load: string };
}

export interface DeviceKeysProps {
  scope: "capture:write" | "browser:read";
  isOwnKey: (token: McpTokenRow) => boolean;
  copy: DeviceKeysCopy;
  inputId: string;
  /** False where this device can't use a new key; the list stays, so a lost one can be ended. */
  canCreate?: boolean;
  /** What is shown once after making a key; the key itself unless given. */
  secretFor?: (plaintext: string) => string;
  modalBanner?: ReactNode;
  modalHint?: string;
}

function keyDetails(t: McpTokenRow, neverUsed: string): string {
  const used = t.last_used_at ? `Last used ${formatDateTime(t.last_used_at)}` : neverUsed;
  if (!t.expires_at) return `${used}.`;
  const ended = new Date(t.expires_at) <= new Date();
  return `${used}. ${ended ? "Stopped working" : "Works until"} ${formatDateTime(t.expires_at)}.`;
}

export function DeviceKeys({
  scope,
  isOwnKey,
  copy,
  inputId,
  canCreate = true,
  secretFor = (plaintext) => plaintext,
  modalBanner,
  modalHint,
}: DeviceKeysProps): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const { confirm, dialog } = useConfirm();
  const [label, setLabel] = useState("");
  const [plaintext, setPlaintext] = useState<string | null>(null);

  const listQ = useQuery({ queryKey: TOKENS_KEY, queryFn: () => client.getJson<McpTokenRow[]>(TOKENS_URL) });
  const refresh = (): void => void qc.invalidateQueries({ queryKey: TOKENS_KEY });

  const mint = useMutation({
    mutationFn: (name: string) =>
      client.postJson<{ label: string; scopes: string[] }, { plaintext: string }>(TOKENS_URL, { label: name, scopes: [scope] }),
    onSuccess: (made) => {
      setPlaintext(secretFor(made.plaintext));
      setLabel("");
      refresh();
    },
  });
  const revoke = useMutation({
    mutationFn: (id: string) => client.delete(`${TOKENS_URL}/${encodeURIComponent(id)}`),
    onSuccess: () => {
      refresh();
      notifyDone(copy.revoked);
    },
  });

  const askRevoke = async (t: McpTokenRow): Promise<void> => {
    const ok = await confirm({ title: `${copy.revoke} ${t.label}?`, description: copy.revokeHelp, confirmLabel: copy.revoke });
    if (ok) revoke.mutate(t.id);
  };
  const create = (e: FormEvent): void => {
    e.preventDefault();
    const name = label.trim();
    if (name) mint.mutate(name);
  };

  const keys = (listQ.data ?? []).filter(isOwnKey);
  const error = mint.error
    ? describeError(mint.error, { action: copy.doing.create })
    : revoke.error
      ? describeError(revoke.error, { action: copy.doing.revoke })
      : null;

  return (
    <PageSection title={copy.title} description={copy.description}>
      <div className="flex flex-col gap-4">
        {listQ.isPending ? (
          <LoadingPlaceholder label={copy.loading}>
            <SkeletonText lines={2} />
          </LoadingPlaceholder>
        ) : listQ.isError ? (
          <ErrorState message={describeError(listQ.error, { action: copy.doing.load }).message} onRetry={() => void listQ.refetch()} />
        ) : keys.length === 0 ? (
          <EmptyState title={copy.empty} helperText={canCreate ? copy.emptyHelp : undefined} />
        ) : (
          <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0">
            {keys.map((t) => (
              <li key={t.id} className="flex min-h-12 items-center gap-2 py-1.5">
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium break-words">{t.label}</div>
                  <div className="text-xs text-muted-foreground">{keyDetails(t, copy.neverUsed)}</div>
                </div>
                <RowActions
                  label={`Actions for ${t.label}`}
                  items={[{ label: copy.revoke, destructive: true, onSelect: () => void askRevoke(t) }]}
                />
              </li>
            ))}
          </ul>
        )}
        <ErrorAlert error={error} />
        {canCreate ? (
          <form className="flex flex-wrap items-end gap-3" onSubmit={create}>
            <div className="flex min-w-48 flex-1 flex-col gap-1.5">
              <Label htmlFor={inputId}>{copy.nameLabel}</Label>
              <Input id={inputId} placeholder={copy.namePlaceholder} value={label} maxLength={64} onChange={(e) => setLabel(e.target.value)} />
            </div>
            <Button type="submit" disabled={!label.trim() || mint.isPending}>
              {copy.create}
            </Button>
          </form>
        ) : null}
      </div>
      {plaintext !== null ? (
        <CopyOnceModal
          open
          title={copy.created}
          plaintext={plaintext}
          onClose={() => setPlaintext(null)}
          extraBanner={modalBanner}
          hint={modalHint}
        />
      ) : null}
      {dialog}
    </PageSection>
  );
}
