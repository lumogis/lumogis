// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Library's "Not read" list: files without a document, each with its reason.

import { useQueryClient } from "@tanstack/react-query";
import { FileQuestion, MoreHorizontal } from "lucide-react";

import type { ApiClient } from "../../api/client";
import { formatBytes } from "../../api/emailAttachments";
import { deleteUnreadFile, type UnreadFile, type UnreadReason } from "../../api/unreadFiles";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { Row, RowList } from "../../components/page/RowList";
import { Button } from "../../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "../../components/ui/dropdown-menu";
import { describeError } from "../../copy/errors";
import { notifyError, notifyRemoved } from "../../copy/feedback";
import { formatDateTime } from "../../util/formatTimestamp";
import { documentsQueryKey } from "./useDocuments";

const REASONS: Record<UnreadReason, string> = {
  too_large: "Too large for Lumogis to read.",
  no_text: "No text found, for example a photo or a scan.",
  blocked: "Held back: it contains text that looks like instructions for an AI.",
  unreadable: "Lumogis couldn't read this file.",
};

function reasonText(reason: UnreadReason): string {
  return REASONS[reason] ?? REASONS.unreadable; // a newer server may send another one
}

function placeText(file: UnreadFile): string {
  const inside = file.folder ? ` / ${file.folder}` : "";
  if (file.area === "upload") return "Your upload";
  if (file.area === "quarantine") return "Set aside from the inbox";
  return `${file.area === "inbox" ? "Inbox" : "Library folder"}${inside}`;
}

export function UnreadFilesList({
  client,
  files,
  loadingMore,
  onMore,
}: {
  client: ApiClient;
  files: UnreadFile[];
  loadingMore: boolean;
  /** Asks for a longer list; absent when these are all. */
  onMore: (() => void) | undefined;
}): JSX.Element {
  const qc = useQueryClient();
  const { confirm, dialog } = useConfirm();

  const remove = async (file: UnreadFile): Promise<void> => {
    const ok = await confirm({
      title: `Delete ${file.name}?`,
      description: "The file is removed from Lumogis.",
      confirmLabel: "Delete",
    });
    if (!ok) return;
    try {
      await deleteUnreadFile(client, file.id);
      notifyRemoved("file");
    } catch (err) {
      notifyError(
        describeError(err, {
          action: "delete this file",
          codes: {
            is_a_document: "This file is in your Library now, so delete it there.",
            used_in_chat: "A chat uses this file, so it can't be deleted here.",
            unread_file_not_found: "This file is no longer in the list.",
          },
        }),
      );
    } finally {
      void qc.invalidateQueries({ queryKey: documentsQueryKey });
    }
  };

  if (files.length === 0) {
    return (
      <p data-testid="unread-empty" className="m-0 text-sm text-muted-foreground">
        Nothing here.
      </p>
    );
  }
  return (
    <>
      <p className="mt-0 mb-2 text-sm text-muted-foreground">
        Lumogis looked at these files but couldn&apos;t add them to your Library.
      </p>
      <RowList data-testid="unread-list" aria-label="Files not read">
        {files.map((file) => (
          <Row
            key={file.id}
            icon={FileQuestion}
            title={file.name}
            wrapDescription
            description={
              <>
                <span className="block text-foreground">{reasonText(file.reason)}</span>
                {[
                  placeText(file),
                  file.size_bytes === null ? "" : formatBytes(file.size_bytes),
                  formatDateTime(file.noted_at, { withTime: false }),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </>
            }
            trailing={
              file.can_delete ? (
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="shrink-0 pointer-coarse:size-11"
                        aria-label={`Actions for ${file.name}`}
                      />
                    }
                  >
                    <MoreHorizontal aria-hidden="true" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="w-auto min-w-40">
                    <DropdownMenuItem variant="destructive" onClick={() => void remove(file)}>
                      Delete
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              ) : undefined
            }
          />
        ))}
      </RowList>
      {onMore ? (
        <Button type="button" variant="outline" className="mt-3" disabled={loadingMore} onClick={onMore}>
          Show more
        </Button>
      ) : null}
      {dialog}
    </>
  );
}
