// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Admin → Health and backups: stack-status + backups + updates, and Data check as a
// section (LUM-1061; the local AI models and answer ratings moved to Settings → AI
// models). Rebuilt on the shared components in LUM-993 plan B Pass 6:
// one plain summary line, Backups, then each service with a status badge and one
// sentence. Versions, runtime kinds, raw codes and shell commands live in a collapsed
// "Details" at the bottom (the secure-address summary text comes from
// secureAddressCopy.ts).

import { useQuery } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import {
  fetchAdminStackStatus,
  type StackServiceState,
  type StackStorageStatus,
} from "../../api/adminStackStatus";
import { useAppUpdateState } from "../../api/adminAppUpdate";
import { fetchAdminBackupStatus } from "../../api/adminBackupStatus";
import { getIntegritySummary } from "../../api/adminIntegrity";
import { safeReleaseUrl, useAdminUpdateStatus, type UpdateStatusResponse } from "../../api/adminUpdateStatus";
import {
  BGE_RERANKER_RAM_ESTIMATE,
  fetchAdminSearchSettings,
  isRerankerBackendActive,
} from "../../api/searchSettings";
import { useAuth } from "../../auth/AuthProvider";
import { GraphOfferLine } from "../../components/GraphOfferLine";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection, Row } from "../../components/page/PageSection";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../../components/ui/collapsible";
import { describeError } from "../../copy/errors";
import { useScrollToHash } from "../settings/useScrollToHash";
import { AdminIntegrityView } from "./AdminIntegrityView";
import { AppUpdatePanel } from "./AppUpdatePanel";
import { formatDateTime } from "../../util/formatTimestamp";
import { safeHttpUrl } from "../../util/safeHttpUrl";
import { SUMMARY_TEXT as SECURE_ADDRESS_SUMMARY } from "./secureAddressCopy";

type BadgeVariant = "default" | "secondary" | "destructive" | "outline";

const SERVICE_BADGE: Record<StackServiceState, { text: string; variant: BadgeVariant; sentence: string }> = {
  healthy: { text: "Running", variant: "default", sentence: "Working normally." },
  degraded: { text: "Needs attention", variant: "destructive", sentence: "Running, but not as well as it should." },
  down: { text: "Not running", variant: "destructive", sentence: "Lumogis cannot reach this right now." },
  not_configured: { text: "Not set up", variant: "outline", sentence: "Not set up on this Lumogis." },
  unknown: { text: "Unknown", variant: "secondary", sentence: "Lumogis could not tell whether this is working." },
};

const STORAGE_BADGE: Record<StackStorageStatus, { text: string; variant: BadgeVariant }> = {
  ok: { text: "Plenty of space", variant: "default" },
  warn: { text: "Getting full", variant: "destructive" },
  critical: { text: "Almost full", variant: "destructive" },
  unknown: { text: "Unknown", variant: "secondary" },
};

const DATA_FOLDER_STATUS_WORDS: Record<string, string> = {
  ok: "in place",
  unmarked: "not marked yet",
  missing: "marker file missing, Lumogis would not start",
  foreign: "belongs to a different Lumogis database, Lumogis would not start",
  damaged: "marker file damaged, Lumogis would not start",
  looks_lost: "indexed files are gone, Lumogis would not start",
  unwritable: "Lumogis cannot write to it",
};

function dataFolderStatusWord(status: string): string {
  return DATA_FOLDER_STATUS_WORDS[status] ?? status;
}

function formatBytes(n: number | null): string {
  if (n == null) return "—";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

const UPDATE_DISMISS_KEY = "lumogis.admin.updateDismissedVersion";

function readDismissedVersion(): string | null {
  try {
    return localStorage.getItem(UPDATE_DISMISS_KEY);
  } catch {
    return null;
  }
}

function writeDismissedVersion(version: string): void {
  try {
    localStorage.setItem(UPDATE_DISMISS_KEY, version);
  } catch {
    // localStorage blocked — dismiss is a no-op
  }
}

/** True when the "newer release" notice is showing (not dismissed); the shell command for it lives in Details. */
function updateNoticeShowing(data: UpdateStatusResponse | undefined, dismissedVersion: string | null): boolean {
  if (!data) return false;
  const { checked, update_available, latest_version } = data;
  return Boolean(
    checked && update_available && !(latest_version != null && dismissedVersion === latest_version),
  );
}

function UpdateStatusCardBody({
  data,
  dismissedVersion,
  onDismiss,
}: {
  data: UpdateStatusResponse;
  dismissedVersion: string | null;
  onDismiss: (latestVersion: string) => void;
}): JSX.Element | null {
  const { checked, update_available, current_version, latest_version, checked_at, error } = data;
  const releaseUrl = safeReleaseUrl(data.release_url);
  const isDismissed =
    update_available && latest_version != null && dismissedVersion === latest_version;

  if (checked && update_available && !isDismissed) {
    return (
      <Alert>
        <AlertDescription className="flex flex-col gap-2">
          <span>
            A newer Lumogis release is available: <strong>{current_version}</strong>
            {latest_version != null ? (
              <>
                {" "}
                → <strong>{latest_version}</strong>
              </>
            ) : null}
            .
          </span>
          <span className="flex flex-wrap items-center gap-2">
            {releaseUrl ? (
              <a
                href={releaseUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="text-accent-text underline underline-offset-2"
              >
                Release notes
              </a>
            ) : null}
            {latest_version != null ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                aria-label={`Dismiss update notification for version ${latest_version}`}
                onClick={() => onDismiss(latest_version)}
              >
                Dismiss
              </Button>
            ) : null}
          </span>
        </AlertDescription>
      </Alert>
    );
  }

  if (checked && update_available && isDismissed) {
    return null;
  }

  if (checked && !update_available && !error) {
    return (
      <p className="m-0 text-sm text-muted-foreground">
        Running the latest release (<strong>{current_version}</strong>).
        {checked_at ? ` Last checked: ${formatDateTime(checked_at)}.` : null}
      </p>
    );
  }

  if (checked && !update_available && error) {
    return (
      <p className="m-0 text-sm text-muted-foreground">
        {error}
        {latest_version ? ` (${latest_version})` : null}
      </p>
    );
  }

  return <p className="m-0 text-sm text-muted-foreground">{error ?? "Update check unavailable."}</p>;
}

export function AdminSystemStatusView(): JSX.Element {
  const { client } = useAuth();
  const [dismissedVersion, setDismissedVersion] = useState<string | null>(() =>
    readDismissedVersion(),
  );

  const status = useQuery({
    queryKey: ["admin", "stack-status"],
    queryFn: () => fetchAdminStackStatus(client),
    refetchInterval: (query) => (query.state.data ? 30_000 : false),
    refetchIntervalInBackground: false,
  });

  const searchSettings = useQuery({
    queryKey: ["admin", "search-settings"],
    queryFn: () => fetchAdminSearchSettings(client),
    enabled: status.isSuccess,
    staleTime: 30_000,
  });

  // LUM-970: fail-quiet. The count is a pointer to Data check, never a reason to
  // show an error on this page; same admin-only gate as the queries above.
  const integrity = useQuery({
    queryKey: ["admin", "integrity"],
    queryFn: () => getIntegritySummary(client),
    enabled: status.isSuccess,
    retry: false,
    staleTime: 60_000,
  });
  const outOfStep = Object.values(integrity.data?.open_counts ?? {}).reduce((n, v) => n + v, 0);

  const backupStatus = useQuery({
    queryKey: ["admin", "backup-status"],
    queryFn: () => fetchAdminBackupStatus(client),
    enabled: status.isSuccess,
    refetchInterval: (query) => (query.state.data ? 30_000 : false),
    refetchIntervalInBackground: false,
  });

  // LUM-1080: shared with the shell's version corner (one query, one request per hour).
  // It no longer waits for stack-status; the card still renders only once that loads.
  const updateStatus = useAdminUpdateStatus();
  const appUpdate = useAppUpdateState();

  // `/settings/health#data-check` (the old Data check addresses) lands on the section.
  useScrollToHash(status.isSuccess);

  const loadError = useMemo(
    () =>
      status.error
        ? describeError(status.error, {
            action: "load the system status",
            statuses: { 403: "Admin role required for system status." },
          })
        : null,
    [status.error],
  );
  if (status.isPending) {
    return (
      <LoadingPlaceholder label="Loading…">
        <SkeletonText lines={6} />
      </LoadingPlaceholder>
    );
  }

  if (status.isError) {
    return (
      <ErrorState
        message={loadError?.message ?? "Lumogis couldn't load the system status."}
        details={loadError?.details}
        onRetry={() => void status.refetch()}
      />
    );
  }

  const d = status.data;
  const showStackControlBanner =
    !d.meta.stack_control_reachable || d.warnings.some((w) => w.code.startsWith("stack_control"));

  const troubled = d.services.filter((s) => s.state === "degraded" || s.state === "down");
  const summary =
    d.meta.overall_status === "ok" && troubled.length === 0
      ? "Everything is running."
      : troubled.length > 0
        ? `${d.meta.overall_status === "down" ? "Lumogis is not fully running" : "Lumogis is running, but some parts need attention"}: ${troubled.map((s) => s.display_name).join(", ")}.`
        : d.meta.overall_status === "down"
          ? "Lumogis is not fully running."
          : "Lumogis is running, but some parts need attention.";
  const summaryOk = d.meta.overall_status === "ok" && troubled.length === 0;

  const backup = backupStatus.data;
  const updateShowing = updateNoticeShowing(updateStatus.data, dismissedVersion);
  // The host command is for a source checkout; a Release install updates from the panel.
  // Without an answer from the update route the line stays, as before.
  const refusalCode = appUpdate.data?.refusal?.code;
  const updateByHand =
    updateShowing && (appUpdate.data === undefined || refusalCode === "checkout" || refusalCode === "install_unknown");
  const searchIndexLines = d.warnings.filter((w) => w.code.startsWith("search_index_"));
  const technicalWarnings = d.warnings.filter((w) => !w.code.startsWith("search_index_"));
  const coverage = backup?.coverage ?? [];
  const dataFolders = backup?.data_folders ?? [];

  return (
    <section data-testid="system-status" className="flex flex-col gap-2">
      <p
        data-testid="system-status-summary"
        className="m-0 flex items-center gap-2 text-sm font-medium"
      >
        <Badge variant={summaryOk ? "default" : "destructive"}>{summaryOk ? "All good" : "Needs attention"}</Badge>
        <span>{summary}</span>
      </p>

      {searchIndexLines.map((w) => (
        <p key={w.code} role="status" className="m-0 text-sm">
          {w.message}
        </p>
      ))}

      {showStackControlBanner ? (
        <p role="status" className="m-0 text-sm text-muted-foreground">
          Lumogis cannot see every part of the system right now, so the list below may be incomplete.
        </p>
      ) : null}

      {backup ? (
        <PageSection
          title="Backups"
          description="A backup is a copy of your Lumogis data you can restore after a disk failure."
        >
          {backup.stale || backup.warnings.length > 0 ? (
            <Alert variant="destructive" className="mb-3">
              <AlertDescription className="flex flex-col gap-1">
                {backup.warnings.length > 0 ? (
                  // Every warning, not the first: a stale-backup warning must not hide
                  // "files are missing from disk" (LUM-892).
                  backup.warnings.map((w) => <p key={w.code} className="m-0">{w.message}</p>)
                ) : (
                  <p className="m-0">
                    {`The last backup is more than ${backup.stale_threshold_hours} hours old. Ask whoever runs the server to take a new one (see Details).`}
                  </p>
                )}
              </AlertDescription>
            </Alert>
          ) : null}
          <dl className="m-0">
            <Row label="Status">
              <Badge variant={backup.enabled ? "default" : "outline"}>{backup.enabled ? "On" : "Off"}</Badge>
            </Row>
            <Row label="Last backup">
              {backup.last_success_at ? formatDateTime(backup.last_success_at) : "No backup yet"}
            </Row>
            <Row label="Size">{formatBytes(backup.total_bytes)}</Row>
            <Row label="Checked">
              {backup.last_verify_status === "ok"
                ? "The last backup checked out fine"
                : backup.last_verify_status === "failed"
                  ? "The last backup failed its check"
                  : "Not checked yet"}
            </Row>
          </dl>
          <p className="mt-3 mb-0 text-sm text-muted-foreground">
            To restore, ask whoever runs the server. A restore is done on that computer, not from this page;
            the steps are under Details.
          </p>
          {outOfStep > 0 ? (
            <p className="mt-3 mb-0 text-sm" data-testid="integrity-pointer">
              {`${outOfStep} thing${outOfStep === 1 ? " is" : "s are"} out of step. `}
              <a
                href="#data-check"
                className="underline"
                onClick={(e) => {
                  e.preventDefault();
                  document.getElementById("data-check")?.scrollIntoView({ block: "start" });
                  window.history.replaceState(window.history.state, "", "#data-check");
                }}
              >
                Go to Data check
              </a>
            </p>
          ) : null}
          {dataFolders.length > 0 ? (
            <div className="mt-3 text-sm" data-testid="data-folders">
              <h3 className="m-0 mb-1 text-sm font-semibold">Data folders</h3>
              <ul className="m-0 list-disc pl-5">
                {dataFolders.map((f) => (
                  <li key={f.id}>
                    {`${f.label} (${f.path}): ${dataFolderStatusWord(f.status)}`}
                    {f.detail ? ` — ${f.detail}` : ""}
                    {f.status !== "ok" && f.status !== "unmarked" ? ` Set by ${f.host_hint}.` : ""}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {coverage.length > 0 ? (
            <div className="mt-3 flex flex-col gap-3 text-sm">
              {(
                [
                  ["Covered", true],
                  ["Not covered", false],
                ] as const
              ).map(([heading, covered]) => (
                <div key={heading}>
                  <h3 className="m-0 mb-1 text-sm font-semibold">{heading}</h3>
                  <ul className="m-0 list-disc pl-5">
                    {coverage
                      .filter((c) => c.covered === covered)
                      .map((c) => (
                        <li key={c.id}>{c.note ? `${c.label} — ${c.note}` : c.label}</li>
                      ))}
                  </ul>
                </div>
              ))}
            </div>
          ) : null}
        </PageSection>
      ) : backupStatus.isError ? (
        <p className="m-0 text-sm text-muted-foreground">Backup status unavailable.</p>
      ) : null}

      <PageSection title="Services" description="The parts Lumogis is made of.">
        <dl className="m-0">
          {d.services.map((s) => {
            const b = SERVICE_BADGE[s.state] ?? SERVICE_BADGE.unknown;
            return (
              <Row key={s.id} label={s.display_name}>
                <span className="flex flex-wrap items-center justify-end gap-2">
                  <Badge variant={b.variant}>{b.text}</Badge>
                  <span className="font-normal text-muted-foreground">{b.sentence}</span>
                </span>
              </Row>
            );
          })}
        </dl>
      </PageSection>

      <PageSection title="Disk space">
        <dl className="m-0">
          {d.storage.map((row) => {
            const b = STORAGE_BADGE[row.status] ?? STORAGE_BADGE.unknown;
            return (
              <Row key={row.mount_id} label={row.path_label}>
                <span className="flex flex-wrap items-center justify-end gap-2">
                  {row.used_bytes != null && row.total_bytes != null
                    ? `${formatBytes(row.used_bytes)} of ${formatBytes(row.total_bytes)}`
                    : "—"}
                  {row.used_percent != null ? ` (${row.used_percent}% used)` : null}
                  <Badge variant={b.variant}>{b.text}</Badge>
                </span>
              </Row>
            );
          })}
        </dl>
      </PageSection>

      {updateStatus.data ? (
        <PageSection title="Software updates">
          <div className="flex flex-col gap-3">
            <UpdateStatusCardBody
              data={updateStatus.data}
              dismissedVersion={dismissedVersion}
              onDismiss={(latestVersion) => {
                writeDismissedVersion(latestVersion);
                setDismissedVersion(latestVersion);
              }}
            />
            {/* LUM-1088: the notes and Update now (or why not), and any run's progress or outcome.
                Dismissing the notice hides the corner and the banner, never this; after a success
                the check says "up to date" and the panel still shows what happened. */}
            <AppUpdatePanel
              fallback={
                updateShowing ? (
                  <p className="m-0 text-sm text-muted-foreground">
                    Ask whoever runs the server to update it (the steps are under Details).
                  </p>
                ) : undefined
              }
            />
          </div>
        </PageSection>
      ) : updateStatus.isError ? (
        <p className="m-0 text-sm text-muted-foreground">Software update status unavailable.</p>
      ) : null}

      {d.secure_address ? (
        <p data-testid="system-status-secure-address" className="m-0 text-sm">
          Secure address: {SECURE_ADDRESS_SUMMARY[d.secure_address.state]}
          {d.secure_address.url ? (
            <>
              {" "}
              (
              {safeHttpUrl(d.secure_address.url) ? (
                <a href={d.secure_address.url} className="text-accent-text underline underline-offset-2">
                  {d.secure_address.url}
                </a>
              ) : (
                d.secure_address.url
              )}
              )
            </>
          ) : null}{" "}
          ·{" "}
          <Link to="/settings/home-address" className="text-accent-text underline underline-offset-2">
            Open Home address
          </Link>
        </p>
      ) : null}

      <GraphOfferLine />

      {/* LUM-1061: Data check is a section of this page (it was its own Settings page). */}
      <section id="data-check" aria-label="Data check" className="flex scroll-mt-20 flex-col gap-2 pt-2">
        <AdminIntegrityView />
      </section>

      <Collapsible>
        <CollapsibleTrigger
          render={<Button type="button" variant="ghost" size="sm" className="-ml-2 group/trigger" />}
        >
          <ChevronDown aria-hidden="true" className="transition-transform group-aria-expanded/trigger:rotate-180" />
          Details
        </CollapsibleTrigger>
        {/* keepMounted: the developer rows stay in the page (as they were) while closed. */}
        <CollapsibleContent keepMounted className="flex flex-col gap-4 pt-2 text-sm">
          <p className="m-0 text-muted-foreground">For whoever runs the server.</p>
          <dl className="m-0">
            <Row label="Overall status">
              {d.meta.overall_status}
              {d.meta.cache_age_sec != null ? ` (cache ${d.meta.cache_age_sec}s)` : null}
            </Row>
            <Row label="Generated">{formatDateTime(d.meta.generated_at)}</Row>
            {searchSettings.data &&
            isRerankerBackendActive(searchSettings.data.reranker_backend_live) &&
            !searchSettings.data.reranker_pending_restart ? (
              <Row label="Search ranking">
                <Badge variant="secondary" data-testid="reranker-active-chip">
                  Reranker active ({BGE_RERANKER_RAM_ESTIMATE})
                </Badge>
              </Row>
            ) : null}
          </dl>

          <div>
            <h3 className="m-0 mb-1 text-sm font-semibold">Services</h3>
            <ul className="m-0 list-disc pl-5">
              {d.services.map((s) => (
                <li key={s.id}>{`${s.display_name}: ${s.state}, ${s.runtime_kind}${s.message ? ` — ${s.message}` : ""}`}</li>
              ))}
            </ul>
          </div>

          {backup ? (
            <div>
              <h3 className="m-0 mb-1 text-sm font-semibold">Backup</h3>
              <ul className="m-0 list-disc pl-5">
                <li>{`Last snapshot: ${backup.last_snapshot_id ?? "none"}`}</li>
                <li>
                  {`Age: ${backup.age_hours != null ? `${backup.age_hours.toFixed(1)}h` : "—"}`}
                </li>
                <li>
                  Stores:{" "}
                  {backup.stores
                    .map((st) => {
                      if (st.skipped) return `${st.id} (skipped)`;
                      if (!st.present) return `${st.id} (missing)`;
                      return st.id === "files" && st.file_count != null
                        ? `files (${st.file_count} files)`
                        : st.id;
                    })
                    .join(", ")}
                </li>
                <li>{`Verify: ${backup.last_verify_status ?? "unknown"}`}</li>
                <li>
                  Take a backup now with <code>make backup</code> on the host. Restoring is covered in the
                  reference manual (Disaster recovery).
                </li>
              </ul>
            </div>
          ) : null}

          {updateByHand ? (
            <p className="m-0">
              Update on the host with <code>make update</code> (see the reference manual — Update mechanism).
            </p>
          ) : null}

          {technicalWarnings.length > 0 ? (
            <div>
              <h3 className="m-0 mb-1 text-sm font-semibold">Warnings</h3>
              <ul className="m-0 list-disc pl-5">
                {technicalWarnings.map((w) => (
                  <li key={w.code}>
                    <code>{w.code}</code> — {w.message}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </CollapsibleContent>
      </Collapsible>
    </section>
  );
}
