// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Multi-file library upload with batch counter (LUM-511 Phase B).

import { useCallback, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import type { ApiClient } from "../../api/client";
import { getIngestBatch, uploadIngestFile, type UploadDestination } from "../../api/ingest";
import { refreshShellState } from "../../api/meShell";
import { SegmentedControl } from "../../components/SegmentedControl";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { PageSection } from "../../components/page/PageSection";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { cn } from "cn";
import { describeError, type DescribedError } from "../../copy/errors";
import { IngestProgressBar } from "./IngestProgressBar";
import { acceptFromLimits, useIngestLimits } from "../chat/attachments/useIngestLimits";
import { documentsQueryKey } from "./useDocuments";
import { useIngestJobProgress } from "./useIngestJobProgress";
import { namesList } from "../../util/namesList";
import { randomUuid } from "../../util/uuid";

interface UploadRow {
  fileName: string;
  jobId: number;
  fileId: string;
}

const ingestBatchQueryKey = (batchId: string) => ["ingest-batch", batchId] as const;

function UploadRowProgress({
  client,
  row,
}: {
  client: ApiClient;
  row: UploadRow;
}): JSX.Element {
  const { data } = useIngestJobProgress(client, row.jobId);
  return (
    <li className="flex flex-col gap-1 py-2" data-job-id={row.jobId}>
      <span className="break-all text-sm font-medium">{row.fileName}</span>
      {data ? (
        <IngestProgressBar
          stage={data.stage}
          progressPct={data.progress_pct ?? 0}
          statusMessage={data.status_message}
        />
      ) : (
        <span className="text-xs text-muted-foreground">Queued…</span>
      )}
    </li>
  );
}

const NO_FAMILY_ACCESS = "You can't save to Family. Ask an admin to turn it on.";

export interface DocumentUploadPanelProps {
  client: ApiClient;
  /** Who else sees Family; with nobody there is no choice to make. */
  familyWith?: readonly string[];
  destination?: UploadDestination;
  onDestinationChange?: (destination: UploadDestination) => void;
}

export function DocumentUploadPanel({
  client,
  familyWith = [],
  destination = "personal",
  onDestinationChange,
}: DocumentUploadPanelProps): JSX.Element {
  const qc = useQueryClient();
  // What the picker offers comes from Core (LUM-1017), the same list the chat's paperclip uses.
  // While it loads, or if the call fails, there is no `accept` and Core decides on upload.
  const limits = useIngestLimits(client);
  const accept = acceptFromLimits(limits, { photos: limits?.ocr_enabled === true });
  // ui Input is a plain function component (no ref), so the hidden file input is
  // reached through its wrapper.
  const dropRef = useRef<HTMLDivElement | null>(null);
  const [rows, setRows] = useState<UploadRow[]>([]);
  const [selectedNames, setSelectedNames] = useState<string[]>([]);
  const [batchId, setBatchId] = useState<string | null>(null);
  const [totalFiles, setTotalFiles] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<DescribedError | null>(null);
  /** Where the running batch goes; the tab can change under it. */
  const [batchDestination, setBatchDestination] = useState<UploadDestination>(destination);
  const shownDestination = uploading ? batchDestination : destination;
  const [dragOver, setDragOver] = useState(false);

  const batchQuery = useQuery({
    queryKey: ingestBatchQueryKey(batchId ?? ""),
    queryFn: () => getIngestBatch(client, batchId!),
    enabled: batchId !== null,
    refetchInterval: (q) => {
      if (uploading) return 1000;
      // Until every uploaded file is counted: the first answers can come before its job.
      const d = q.state.data;
      return d && d.completed + d.failed < rows.length ? 1000 : false;
    },
  });

  // The Library normally hears of each finished file; if that message is lost, look once at the end.
  const counted = batchQuery.data;
  const batchDone =
    !uploading &&
    rows.length > 0 &&
    counted !== undefined &&
    counted.completed + counted.failed >= rows.length;
  useEffect(() => {
    if (batchDone) void qc.invalidateQueries({ queryKey: documentsQueryKey });
  }, [batchDone, qc]);

  const onFilesSelected = useCallback(
    async (fileList: FileList | null) => {
      if (!fileList || fileList.length === 0) return;
      const files = Array.from(fileList);
      const bid = randomUuid();
      setBatchId(bid);
      setTotalFiles(files.length);
      setSelectedNames(files.map((f) => f.name));
      setRows([]);
      setUploading(true);
      setBatchDestination(destination);
      setError(null);

      try {
        for (const file of files) {
          try {
            // One batch has one destination: the one shown when the files were chosen.
            const res = await uploadIngestFile(client, file, { batchId: bid, destination });
            setRows((prev) => [
              ...prev,
              { fileName: file.name, jobId: res.job_id, fileId: res.file_id },
            ]);
          } catch (err) {
            // One alert for the whole batch: each failed file adds its own sentence.
            const d = describeError(err, {
              action: `upload ${file.name}`,
              codes: { no_family_access: NO_FAMILY_ACCESS },
              statuses: { 415: `Lumogis can't read ${file.name}: that kind of file isn't supported.` },
            });
            // Access was taken away: the choice goes once the shell is read again.
            if (d.code === "no_family_access") refreshShellState();
            setError((prev) =>
              prev?.message.includes(d.message)
                ? prev
                : prev
                ? {
                    ...d,
                    message: `${prev.message} ${d.message}`,
                    details: [prev.details, d.details].filter(Boolean).join("\n\n") || null,
                  }
                : d,
            );
          }
        }
      } finally {
        setUploading(false);
        void qc.invalidateQueries({ queryKey: documentsQueryKey });
      }
    },
    [client, destination, qc],
  );

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    if (uploading) return;
    void onFilesSelected(e.dataTransfer.files);
  };

  const batch = batchQuery.data;
  const finishedCount = batch ? batch.completed + batch.failed : 0;
  const showCounter = totalFiles > 0;
  const chipNames =
    rows.length > 0
      ? rows.map((r) => r.fileName)
      : selectedNames;

  return (
    <div data-testid="document-upload-panel">
      <PageSection title="Upload documents">
        {familyWith.length > 0 ? (
          <div className="mb-3 flex min-w-0 flex-col items-start gap-1">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="text-sm font-medium">Who can see it</span>
              <SegmentedControl
                ariaLabel="Who can see it"
                testId="upload-destination"
                value={shownDestination}
                onChange={(v) => onDestinationChange?.(v as UploadDestination)}
                options={[
                  { value: "personal", label: "Only me", disabled: uploading },
                  { value: "family", label: "Family", disabled: uploading },
                ]}
              />
            </div>
            {shownDestination === "family" ? (
              <p className="m-0 text-sm text-muted-foreground">
                {namesList(familyWith)} will see it too once Lumogis has read it.
              </p>
            ) : null}
          </div>
        ) : null}
        <div
          ref={dropRef}
          className={cn(
            "flex flex-col items-center gap-3 rounded-lg border border-dashed p-6 text-center",
            dragOver ? "border-primary bg-muted" : "border-border",
          )}
          onDragEnter={(e) => {
            e.preventDefault();
            if (!uploading) setDragOver(true);
          }}
          onDragOver={(e) => {
            e.preventDefault();
            if (!uploading) setDragOver(true);
          }}
          onDragLeave={(e) => {
            e.preventDefault();
            if (e.currentTarget === e.target) setDragOver(false);
          }}
          onDrop={onDrop}
        >
          <Input
            type="file"
            multiple
            accept={accept}
            disabled={uploading}
            aria-label="Choose files to upload"
            tabIndex={-1}
            className="sr-only"
            onChange={(e) => {
              void onFilesSelected(e.target.files);
              e.target.value = "";
            }}
          />
          <p className="m-0 text-sm text-muted-foreground">
            Drop files here or choose from your device.
          </p>
          <Button
            type="button"
            variant="secondary"
            disabled={uploading}
            onClick={() => dropRef.current?.querySelector("input")?.click()}
          >
            Choose files
          </Button>
        </div>
        {chipNames.length > 0 ? (
          <ul className="m-0 mt-3 flex list-none flex-wrap gap-2 p-0" aria-label="Selected files">
            {chipNames.map((name) => (
              <li key={name}>
                <Badge variant="secondary" className="h-auto whitespace-normal break-all">
                  {name}
                </Badge>
              </li>
            ))}
          </ul>
        ) : null}
        {showCounter ? (
          <p className="m-0 mt-3 text-sm text-muted-foreground" data-testid="ingest-batch-counter">
            {finishedCount} of {totalFiles}
          </p>
        ) : null}
        <ErrorAlert error={error} className="mt-3" />
        {rows.length > 0 ? (
          <ul className="m-0 mt-3 list-none divide-y divide-border p-0">
            {rows.map((row) => (
              <UploadRowProgress key={row.jobId} client={client} row={row} />
            ))}
          </ul>
        ) : null}
      </PageSection>
    </div>
  );
}
