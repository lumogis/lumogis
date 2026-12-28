// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The files and photos on a sent question (LUM-1017). A file kept in the reader's Library
// links to its page there; Core resolves that link per reader, so a stored id is never a
// grant. Every other state says what happened to the Library copy and has no link. File
// names are text nodes only.

import { FileText } from "lucide-react";
import { Link } from "react-router-dom";

import type { MessageAttachment } from "../../../api/chatAttachments";
import { libraryLabel } from "./copy";

const CHIP =
  "inline-flex max-w-full min-w-0 items-center gap-1.5 rounded-full border border-border bg-background px-2.5 py-1 text-xs text-foreground";

function Name({ item }: { item: MessageAttachment }): JSX.Element {
  return (
    <>
      <FileText className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="truncate">{item.filename}</span>
    </>
  );
}

export function MessageAttachments({ items }: { items: readonly MessageAttachment[] }): JSX.Element | null {
  if (items.length === 0) return null;
  return (
    <ul className="m-0 flex max-w-[85%] list-none flex-wrap justify-end gap-1.5 p-0" data-testid="message-attachments">
      {items.map((item) => {
        const label = libraryLabel(item.library, item.source);
        const href = item.library === "kept" && item.document_id !== null ? `/documents/${item.document_id}` : null;
        return (
          <li key={item.attachment_id} data-library={item.library} className="flex min-w-0 max-w-full flex-col items-end gap-0.5">
            {href !== null ? (
              <Link to={href} className={`${CHIP} hover:bg-muted`} data-testid="message-attachment">
                <Name item={item} />
              </Link>
            ) : (
              <span className={CHIP} data-testid="message-attachment">
                <Name item={item} />
              </span>
            )}
            {label !== null ? <span className="px-1 text-xs text-muted-foreground">{label}</span> : null}
          </li>
        );
      })}
    </ul>
  );
}
