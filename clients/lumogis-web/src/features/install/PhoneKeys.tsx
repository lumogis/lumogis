// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-978 — phone keys: MCP tokens with the `capture:write` scope, which only save notes. Listed
// here with their last use; the keys of connected AI apps are on their own page.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type JSX } from "react";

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
import { isLoopbackHost } from "../../api/invites";
import type { McpTokenRow } from "../../api/mcpTokens";
import { useAuth } from "../../auth/AuthProvider";
import { describeError } from "../../copy/errors";
import { notifyDone } from "../../copy/feedback";
import { SHARE_COPY } from "../../copy/share";
import { usePhoneAddress } from "../../pwa/install/usePhoneAddress";
import { formatDateTime } from "../../util/formatTimestamp";
import { CopyOnceModal } from "../_shared/CopyOnceModal";
import { isPhoneKey } from "../me/mcpTokenDisplay";

const COPY = SHARE_COPY.keys;
const TOKENS_URL = "/api/v1/me/mcp-tokens";
const TOKENS_KEY = ["mcp", "me"];

function keyDetails(t: McpTokenRow): string {
  const used = t.last_used_at ? `Last used ${formatDateTime(t.last_used_at)}` : COPY.neverUsed;
  if (!t.expires_at) return `${used}.`;
  const ended = new Date(t.expires_at) <= new Date();
  return `${used}. ${ended ? "Stopped working" : "Works until"} ${formatDateTime(t.expires_at)}.`;
}

export function PhoneKeys(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const { confirm, dialog } = useConfirm();
  const { effectiveUrl } = usePhoneAddress();
  // "localhost" means the phone itself on a phone, so it is never offered as the address.
  const address = effectiveUrl ?? (isLoopbackHost(window.location.hostname) ? null : window.location.origin);
  const [label, setLabel] = useState("");
  const [plaintext, setPlaintext] = useState<string | null>(null);

  const listQ = useQuery({ queryKey: TOKENS_KEY, queryFn: () => client.getJson<McpTokenRow[]>(TOKENS_URL) });
  const refresh = (): void => void qc.invalidateQueries({ queryKey: TOKENS_KEY });

  const mint = useMutation({
    mutationFn: (name: string) =>
      client.postJson<{ label: string; scopes: string[] }, { plaintext: string }>(TOKENS_URL, {
        label: name,
        scopes: ["capture:write"],
      }),
    onSuccess: (made) => {
      setPlaintext(made.plaintext);
      setLabel("");
      refresh();
    },
  });
  const revoke = useMutation({
    mutationFn: (id: string) => client.delete(`${TOKENS_URL}/${encodeURIComponent(id)}`),
    onSuccess: () => {
      refresh();
      notifyDone("Phone key revoked.");
    },
  });

  const askRevoke = async (t: McpTokenRow): Promise<void> => {
    const ok = await confirm({ title: `Revoke ${t.label}?`, description: COPY.revokeHelp, confirmLabel: "Revoke" });
    if (ok) revoke.mutate(t.id);
  };
  const create = (e: FormEvent): void => {
    e.preventDefault();
    const name = label.trim();
    if (name) mint.mutate(name);
  };

  const keys = (listQ.data ?? []).filter(isPhoneKey);
  const error = mint.error
    ? describeError(mint.error, { action: "create the phone key" })
    : revoke.error
      ? describeError(revoke.error, { action: "revoke the phone key" })
      : null;

  return (
    <PageSection title={COPY.title} description={COPY.description}>
      <div className="flex flex-col gap-4">
        {listQ.isPending ? (
          <LoadingPlaceholder label="Loading your phone keys…">
            <SkeletonText lines={2} />
          </LoadingPlaceholder>
        ) : listQ.isError ? (
          <ErrorState
            message={describeError(listQ.error, { action: "load your phone keys" }).message}
            onRetry={() => void listQ.refetch()}
          />
        ) : keys.length === 0 ? (
          <EmptyState title={COPY.empty} helperText={COPY.emptyHelp} />
        ) : (
          <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0">
            {keys.map((t) => (
              <li key={t.id} className="flex min-h-12 items-center gap-2 py-1.5">
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium break-words">{t.label}</div>
                  <div className="text-xs text-muted-foreground">{keyDetails(t)}</div>
                </div>
                <RowActions
                  label={`Actions for ${t.label}`}
                  items={[{ label: "Revoke", destructive: true, onSelect: () => void askRevoke(t) }]}
                />
              </li>
            ))}
          </ul>
        )}
        <ErrorAlert error={error} />
        <form className="flex flex-wrap items-end gap-3" onSubmit={create}>
          <div className="flex min-w-48 flex-1 flex-col gap-1.5">
            <Label htmlFor="new-phone-key-name">{COPY.nameLabel}</Label>
            <Input
              id="new-phone-key-name"
              placeholder={COPY.namePlaceholder}
              value={label}
              maxLength={64}
              onChange={(e) => setLabel(e.target.value)}
            />
          </div>
          <Button type="submit" disabled={!label.trim() || mint.isPending}>
            {COPY.create}
          </Button>
        </form>
      </div>
      {plaintext !== null ? (
        <CopyOnceModal
          open
          title={COPY.created}
          plaintext={plaintext}
          onClose={() => setPlaintext(null)}
          extraBanner={
            address ? (
              <p className="m-0 text-sm">
                {COPY.addressLabel}: <span className="font-mono break-all">{address}</span>
              </p>
            ) : null
          }
        />
      ) : null}
      {dialog}
    </PageSection>
  );
}
