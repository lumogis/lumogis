// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The chips above the composer's text box (LUM-1017): a thumbnail (a photo's own local
// preview) or a file icon, the name, what is happening to it, and Remove (and Retry when
// trying again can help). File names are text nodes only.

import { FileText, RotateCcw, X } from "lucide-react";

import { Button } from "../../../components/ui/button";
import { formatBytes } from "../../../api/emailAttachments";
import { ATTACHED_FILES_LABEL, READING, READY, READY_NO_TEXT, pagesReadLabel, removeLabel, retryLabel, uploadingLabel } from "./copy";
import type { AttachmentChip } from "./useChatAttachments";

function statusText(chip: AttachmentChip): string {
  switch (chip.phase) {
    case "uploading":
      return uploadingLabel(chip.pct);
    case "reading":
      return READING;
    case "failed":
      return chip.error ?? "";
    case "ready":
      if ((chip.info?.ocr_pages_skipped ?? 0) > 0) return pagesReadLabel(chip.info?.pages_read_limit ?? null);
      // `has_text` is only known once Core has read the file.
      return chip.info !== undefined && !chip.info.has_text ? READY_NO_TEXT : READY;
  }
}

export interface AttachmentChipsProps {
  chips: readonly AttachmentChip[];
  onRemove(localId: string): void;
  onRetry(localId: string): void;
}

export function AttachmentChips({ chips, onRemove, onRetry }: AttachmentChipsProps): JSX.Element | null {
  if (chips.length === 0) return null;
  return (
    <ul aria-label={ATTACHED_FILES_LABEL} className="m-0 flex list-none flex-wrap gap-1.5 p-1" data-testid="attachment-chips">
      {chips.map((chip) => (
        <li
          key={chip.localId}
          data-testid="attachment-chip"
          data-phase={chip.phase}
          className="flex max-w-full min-w-0 items-center gap-2 rounded-lg border border-border bg-muted/40 py-1 pr-1 pl-1 text-xs sm:max-w-[16rem]"
        >
          {chip.previewUrl ? (
            <img src={chip.previewUrl} alt="" className="size-9 shrink-0 rounded-md object-cover" />
          ) : (
            <span className="flex size-9 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
              <FileText className="size-4" aria-hidden="true" />
            </span>
          )}
          <span className="flex min-w-0 flex-1 flex-col">
            <span className="truncate font-medium text-foreground">{chip.name}</span>
            <span className={chip.phase === "failed" ? "truncate text-destructive" : "truncate text-muted-foreground"}>
              {statusText(chip)}
              {chip.phase === "ready" && chip.size > 0 ? <span className="sr-only">{`, ${formatBytes(chip.size)}`}</span> : null}
            </span>
            {chip.phase === "uploading" ? (
              // A native <progress> (implicit progressbar role): the fill needs no inline width.
              <progress
                value={chip.pct}
                max={100}
                aria-valuenow={chip.pct}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label={`Uploading ${chip.name}`}
                className="mt-0.5 block h-1 w-full overflow-hidden rounded-full bg-border [&::-moz-progress-bar]:bg-primary [&::-webkit-progress-bar]:bg-border [&::-webkit-progress-value]:bg-primary [&::-webkit-progress-value]:transition-all"
              />
            ) : null}
          </span>
          {chip.phase === "failed" && chip.retryable ? (
            <Button type="button" variant="ghost" size="icon-xs" aria-label={retryLabel(chip.name)} onClick={() => onRetry(chip.localId)}>
              <RotateCcw aria-hidden="true" />
            </Button>
          ) : null}
          <Button type="button" variant="ghost" size="icon-xs" aria-label={removeLabel(chip.name)} onClick={() => onRemove(chip.localId)}>
            <X aria-hidden="true" />
          </Button>
        </li>
      ))}
    </ul>
  );
}
