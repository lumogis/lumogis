// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Names Lumogis won't learn → Household (LUM-960). The household list of
// names Lumogis never learns for anyone; it used to live on the legacy graph page. A
// fresh install already holds a long shipped list, so the list gets a count and a
// filter. The server's file path is never shown.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { notifyDone, notifyRemoved } from "@/copy/feedback";

import {
  addStopPhrase,
  fetchStopPhrases,
  removeStopPhrase,
  STOP_PHRASES_QUERY_KEY,
} from "../../api/kgAdmin";
import { useAuth } from "../../auth/AuthProvider";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { EmptyState } from "../../components/page/EmptyState";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { describeError, type DescribedError } from "../../copy/errors";
import { help } from "../../copy/help";

const FILTER_FROM = 20;
const STATUSES = {
  400: "The name may already be on the list, or already gone. Reload the list and try again.",
} as const;

export function AdminStopPhrasesView(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const { confirm, dialog } = useConfirm();
  const [phrase, setPhrase] = useState("");
  const [filter, setFilter] = useState("");
  const [message, setMessage] = useState<DescribedError | null>(null);

  const q = useQuery({
    queryKey: STOP_PHRASES_QUERY_KEY,
    queryFn: ({ signal }) => fetchStopPhrases(client, signal),
  });

  const refresh = (): void => void qc.invalidateQueries({ queryKey: STOP_PHRASES_QUERY_KEY });
  const fail = (e: unknown): void =>
    setMessage(describeError(e, { action: "change the household list", statuses: STATUSES }));

  const add = useMutation({
    mutationFn: (p: string) => addStopPhrase(client, p),
    onSuccess: () => {
      setMessage(null);
      setPhrase("");
      notifyDone("Added.");
      refresh();
    },
    onError: fail,
  });
  const remove = useMutation({
    mutationFn: (p: string) => removeStopPhrase(client, p),
    onSuccess: () => {
      setMessage(null);
      notifyRemoved("name");
      refresh();
    },
    onError: fail,
  });

  const removeAfterAsking = async (p: string): Promise<void> => {
    const ok = await confirm({
      title: `Remove "${p}"?`,
      description: "Lumogis can learn it again from new documents.",
      confirmLabel: "Remove",
    });
    if (ok) remove.mutate(p);
  };

  const submit = (e: FormEvent): void => {
    e.preventDefault();
    const trimmed = phrase.trim();
    if (!trimmed) return;
    // The list file treats a line starting with # as a comment, so such a name would never show up.
    if (trimmed.startsWith("#")) {
      setMessage({
        message: "A name cannot start with #.",
        details: null,
        code: null,
        status: null,
      });
      return;
    }
    setMessage(null);
    add.mutate(trimmed);
  };

  const all = q.data?.phrases ?? [];
  const needle = filter.trim().toLowerCase();
  const shown = needle ? all.filter((p) => p.toLowerCase().includes(needle)) : all;
  const busy = add.isPending || remove.isPending;

  return (
    <section data-testid="admin-stop-phrases">
      <p className="mb-4 text-sm text-muted-foreground">
        Lumogis never learns these names for anyone in the household.
      </p>
      <PageSection title="Household list" info={help.wontLearn.household}>
        <form className="mb-3 flex flex-wrap items-center gap-2" onSubmit={submit}>
          <Input
            aria-label="Name to add"
            className="max-w-xs"
            maxLength={200}
            value={phrase}
            disabled={add.isPending}
            onChange={(e) => setPhrase(e.target.value)}
          />
          <Button type="submit" disabled={add.isPending || phrase.trim() === ""}>
            Add
          </Button>
        </form>
        <ErrorAlert error={message} className="mb-3" />
        {q.isPending ? (
          <LoadingPlaceholder label="Loading the household list…">
            <SkeletonText lines={4} />
          </LoadingPlaceholder>
        ) : null}
        {q.isError ? (
          <ErrorState
            message="Lumogis couldn't load the household list."
            onRetry={() => void q.refetch()}
          />
        ) : null}
        {q.data && all.length === 0 ? (
          <EmptyState className="py-4" title="No household names yet." />
        ) : null}
        {q.data && all.length > 0 ? (
          <>
            <p className="m-0 mb-2 text-sm text-muted-foreground">
              {all.length} {all.length === 1 ? "name" : "names"}
            </p>
            {all.length > FILTER_FROM ? (
              <Input
                aria-label="Find a name"
                placeholder="Find a name"
                className="mb-2 max-w-xs"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            ) : null}
            <ul className="m-0 flex list-none flex-col divide-y divide-border p-0" role="list">
              {shown.map((p) => (
                <li
                  key={p}
                  className="flex min-h-12 flex-wrap items-center justify-between gap-x-3 gap-y-1 py-1.5 text-sm"
                >
                  <span className="min-w-0 break-words">{p}</span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    aria-label={`Remove ${p}`}
                    onClick={() => void removeAfterAsking(p)}
                  >
                    Remove
                  </Button>
                </li>
              ))}
            </ul>
          </>
        ) : null}
      </PageSection>
      {dialog}
    </section>
  );
}
