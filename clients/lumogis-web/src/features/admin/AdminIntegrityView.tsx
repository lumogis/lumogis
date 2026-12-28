// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Health and backups → Data check (LUM-970; a section of Health since LUM-1061): where the files on disk, the document index and
// the search index disagree. The page only describes. Every fix is one item at a time,
// behind a confirmation, and no fix deletes a file. The findings are computed on the
// server (the pytest suites prove that); this page shows them.

import { notifyDone } from "@/copy/feedback";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  applyIntegrityAction,
  downloadIntegrityExport,
  downloadIntegrityFile,
  FINDING_KINDS,
  getIntegritySummary,
  integrityErrorText,
  listIntegrityFindings,
  startIntegrityRun,
  type FindingKind,
  type IntegrityFinding,
} from "../../api/adminIntegrity";
import { useAuth } from "../../auth/AuthProvider";
import { EmptyState } from "../../components/page/EmptyState";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Alert, AlertDescription } from "../../components/ui/alert";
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
import { formatDateTime } from "../../util/formatTimestamp";

const KIND_LABEL: Record<FindingKind, string> = {
  file_untracked: "Files Lumogis does not know about",
  file_missing: "Indexed files missing from disk",
  document_no_vectors: "Documents that cannot be searched",
  vectors_orphaned: "Search entries with no source",
  checksum_mismatch: "Files that changed",
};

const KIND_SENTENCE: Record<FindingKind, string> = {
  file_untracked: "This file is on disk, but no document or note points at it.",
  file_missing: "Lumogis lists this file, but it is no longer on disk.",
  document_no_vectors: "This document is indexed, but its text is missing from search.",
  vectors_orphaned: "This search entry points at something that no longer exists.",
  checksum_mismatch:
    "This file is not the one Lumogis stored. Restore it from a backup (Health and backups), or if you replaced it on purpose, delete the document and upload it again.",
};

type RowAction = "reingest" | "remove";

const CONFIRM: Record<RowAction, { title: string; confirm: string }> = {
  reingest: { title: "Index this document again?", confirm: "Index again" },
  remove: { title: "Remove this?", confirm: "Remove" },
};

/** Shared text an earlier un-share left in search; the document itself is fine. */
function isSharedCopy(f: IntegrityFinding): boolean {
  return f.detail["shared_copy"] === true;
}

function removeText(f: IntegrityFinding): string {
  if (isSharedCopy(f)) {
    return "The shared text is removed from search. The document itself stays with its owner.";
  }
  switch (f.kind) {
    case "file_untracked":
      return "The file is moved to integrity-removed in the workspace and stays in backups until you delete that folder. Nothing is deleted.";
    case "file_missing":
      return "The entry is removed from the index. The file is already gone.";
    case "document_no_vectors":
      return "The document is removed. Its file stays on disk.";
    default:
      return "The orphaned search entry is removed. Nothing else is changed.";
  }
}

function describe(f: IntegrityFinding): string {
  const reason = f.detail["reason"];
  if (f.kind === "file_untracked" && reason === "ingest_failed") {
    return "This file was uploaded but could not be indexed.";
  }
  if (isSharedCopy(f)) {
    return "This document is no longer shared, but the household can still find its text.";
  }
  return KIND_SENTENCE[f.kind];
}

function fileName(path: string | null): string {
  if (!path) return "item";
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}

export function AdminIntegrityView(): JSX.Element {
  const { client, user } = useAuth();
  const qc = useQueryClient();
  const isAdmin = user?.role === "admin";
  const [kind, setKind] = useState<FindingKind | null>(null);
  const [pending, setPending] = useState<{ finding: IntegrityFinding; action: RowAction } | null>(null);
  const [message, setMessage] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const summary = useQuery({
    queryKey: ["admin", "integrity"],
    queryFn: () => getIntegritySummary(client),
    enabled: isAdmin,
    refetchInterval: (q) => (q.state.data?.running ? 3000 : false),
  });
  const running = summary.data?.running ?? false;

  const findings = useInfiniteQuery({
    queryKey: ["admin", "integrity", "findings", kind],
    queryFn: ({ pageParam }) => listIntegrityFindings(client, { kind, cursor: pageParam }),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: isAdmin,
    // A finished run changes what is listed.
    refetchInterval: running ? 3000 : false,
  });

  const refresh = (): void => {
    void qc.invalidateQueries({ queryKey: ["admin", "integrity"] });
  };

  const run = useMutation({
    mutationFn: (body: Parameters<typeof startIntegrityRun>[1]) => startIntegrityRun(client, body),
    onSuccess: () => {
      // Clear an alert left by a failed earlier attempt; the toast says it started.
      setMessage(null);
      notifyDone("Check started.");
      refresh();
    },
    onError: (e) => setMessage({ tone: "error", text: integrityErrorText(e) }),
  });

  const act = useMutation({
    mutationFn: (v: { id: number; action: RowAction }) => applyIntegrityAction(client, v.id, v.action),
    onSuccess: (r) => {
      setMessage({ tone: "ok", text: r.result });
      refresh();
    },
    onError: (e) => {
      setMessage({ tone: "error", text: integrityErrorText(e) });
      refresh();
    },
  });

  const exportCsv = useMutation({
    mutationFn: () => downloadIntegrityExport(client, { kind }),
    onSuccess: ({ truncatedAt }) => {
      setMessage(
        truncatedAt === null
          ? null
          : { tone: "ok", text: `The file holds the newest ${truncatedAt.toLocaleString()} items.` },
      );
    },
    onError: (e) => setMessage({ tone: "error", text: integrityErrorText(e) }),
  });

  const download = useMutation({
    mutationFn: (f: IntegrityFinding) => downloadIntegrityFile(client, f.id, fileName(f.path)),
    onError: (e) => setMessage({ tone: "error", text: integrityErrorText(e) }),
  });

  if (summary.isPending) {
    return (
      <LoadingPlaceholder label="Loading the data check…">
        <SkeletonText lines={4} />
      </LoadingPlaceholder>
    );
  }
  if (summary.isError) {
    return <ErrorState message={integrityErrorText(summary.error)} onRetry={() => void summary.refetch()} />;
  }

  const s = summary.data;
  const shown: IntegrityFinding[] = findings.data?.pages.flatMap((p) => p.findings) ?? [];
  const total = FINDING_KINDS.reduce((n, k) => n + (s.open_counts[k] ?? 0), 0);
  const shownCount = kind ? (s.open_counts[kind] ?? 0) : total;
  const deletedFiles = s.last_run?.counts.stats.deleted_document_files ?? 0;
  const last = s.last_run;

  return (
    <section data-testid="integrity" className="flex flex-col gap-2">
      <PageSection
        title="Data check"
        description={
          total === 0
            ? "Everything on disk, in the document index and in search agrees."
            : `${total} thing${total === 1 ? " is" : "s are"} out of step. Nothing is changed until you confirm it, one item at a time.`
        }
      >
        {message ? (
          <Alert
            variant={message.tone === "error" ? "destructive" : "default"}
            className="mb-3"
            role={message.tone === "error" ? "alert" : "status"}
          >
            <AlertDescription>{message.text}</AlertDescription>
          </Alert>
        ) : null}
        <p className="m-0 mb-3 text-sm text-muted-foreground" data-testid="integrity-last-run">
          {running
            ? "A check is running now."
            : last
              ? last.status === "done"
                ? `Last checked ${formatDateTime(last.finished_at ?? last.started_at)}.`
                : last.status === "failed"
                  ? `The last check could not finish (${formatDateTime(last.started_at)}). Findings from the parts that finished are shown.`
                  : `The last check was interrupted (${formatDateTime(last.started_at)}).`
              : "No check has run yet."}
          {s.enabled ? " It runs every night." : " The nightly check is off."}
        </p>
        {deletedFiles > 0 ? (
          <p className="m-0 mb-3 text-sm" data-testid="integrity-deleted-files">
            {`${deletedFiles} file${deletedFiles === 1 ? "" : "s"} of deleted documents ${deletedFiles === 1 ? "is" : "are"} still on disk.`}
          </p>
        ) : null}
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            disabled={running || run.isPending}
            onClick={() => run.mutate({ mode: "full" })}
          >
            Run full check
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={running || run.isPending || shown.length === 0}
            onClick={() => run.mutate({ mode: "recheck", finding_ids: shown.slice(0, 200).map((f) => f.id) })}
          >
            Re-check these
          </Button>
        </div>
      </PageSection>

      <PageSection title="What is out of step">
        <div className="mb-3 flex flex-wrap gap-2" role="group" aria-label="Filter by kind">
          <Button type="button" size="sm" variant={kind === null ? "default" : "outline"} onClick={() => setKind(null)}>
            {`All (${total})`}
          </Button>
          {FINDING_KINDS.map((k) => (
            <Button
              key={k}
              type="button"
              size="sm"
              variant={kind === k ? "default" : "outline"}
              onClick={() => setKind(k)}
            >
              {`${KIND_LABEL[k]} (${s.open_counts[k] ?? 0})`}
            </Button>
          ))}
        </div>
        <div className="mb-3">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={exportCsv.isPending || shownCount === 0}
            onClick={() => exportCsv.mutate()}
          >
            Download CSV
          </Button>
        </div>

        {findings.isPending ? (
          <SkeletonText lines={3} />
        ) : findings.isError ? (
          <ErrorState message={integrityErrorText(findings.error)} onRetry={() => void findings.refetch()} />
        ) : shown.length === 0 ? (
          <EmptyState title="Nothing to fix" helperText="No items are out of step here." />
        ) : (
          <ul className="m-0 list-none p-0" data-testid="integrity-findings">
            {shown.map((f) => (
              <li key={f.id} className="border-b py-3 last:border-b-0" data-testid={`finding-${f.id}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium">{KIND_LABEL[f.kind]}</span>
                  {f.informational ? <Badge variant="outline">Informational</Badge> : null}
                </div>
                <p className="m-0 mt-1 text-sm break-all text-muted-foreground">{f.path ?? f.area}</p>
                <p className="m-0 mt-1 text-sm">{describe(f)}</p>
                {f.actions_note ? <p className="m-0 mt-1 text-sm text-muted-foreground">{f.actions_note}</p> : null}
                {f.actions.length > 0 ? (
                  <div className="mt-2 flex flex-wrap gap-2">
                    {f.actions.includes("reingest") ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={act.isPending}
                        onClick={() => setPending({ finding: f, action: "reingest" })}
                      >
                        Index again
                      </Button>
                    ) : null}
                    {f.actions.includes("remove") ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={act.isPending}
                        onClick={() => setPending({ finding: f, action: "remove" })}
                      >
                        Remove
                      </Button>
                    ) : null}
                    {f.actions.includes("download") ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={download.isPending}
                        onClick={() => download.mutate(f)}
                      >
                        Download
                      </Button>
                    ) : null}
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        )}
        {findings.hasNextPage ? (
          <Button
            type="button"
            variant="outline"
            className="mt-3"
            disabled={findings.isFetchingNextPage}
            onClick={() => void findings.fetchNextPage()}
          >
            Show more
          </Button>
        ) : null}
        <p className="m-0 mt-3 text-sm text-muted-foreground">
          Folder problems, such as a disk that is not mounted, are listed under Backups, above.
        </p>
      </PageSection>

      <AlertDialog open={pending !== null} onOpenChange={(open) => (open ? undefined : setPending(null))}>
        <AlertDialogContent>
          {pending ? (
            <>
              <AlertDialogHeader>
                <AlertDialogTitle>{CONFIRM[pending.action].title}</AlertDialogTitle>
                <AlertDialogDescription>
                  {pending.action === "reingest"
                    ? "Lumogis reads the file again and rebuilds its search entries."
                    : removeText(pending.finding)}
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>Cancel</AlertDialogCancel>
                <AlertDialogAction
                  onClick={() => {
                    const { finding, action } = pending;
                    setPending(null);
                    act.mutate({ id: finding.id, action });
                  }}
                >
                  {CONFIRM[pending.action].confirm}
                </AlertDialogAction>
              </AlertDialogFooter>
            </>
          ) : null}
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
