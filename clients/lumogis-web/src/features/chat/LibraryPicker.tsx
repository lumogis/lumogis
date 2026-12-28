// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "From your Library" (LUM-1040): a dialog that lists Library documents and hands the chosen
// one's id to `onPick`. It searches by name on the server (`GET /api/v1/documents?q=`), so a
// document older than the 100 newest is found by typing part of its name. Only documents that
// have been read (chunk_count > 0) are listed.

import { useQuery } from "@tanstack/react-query";
import { FileText } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

import type { ApiClient } from "../../api/client";
import { listDocuments, type DocumentSummary } from "../../api/documents";
import { useDebounced } from "../../hooks/useDebounced";
import {
  LIBRARY_PICKER_EMPTY,
  LIBRARY_PICKER_ERROR,
  LIBRARY_PICKER_SEARCH,
  LIBRARY_PICKER_TITLE,
} from "../projects/copy";

export interface LibraryPickerProps {
  client: ApiClient;
  open: boolean;
  onOpenChange(open: boolean): void;
  /** The chosen document's id (a Library row the caller can open). */
  onPick(documentId: number): void;
  /** Words under the title, e.g. where the file will go. */
  description?: string;
}

export function LibraryPicker({
  client,
  open,
  onOpenChange,
  onPick,
  description = "Choose a document from your Library.",
}: LibraryPickerProps): JSX.Element {
  const [text, setText] = useState("");
  const q = useDebounced(text.trim(), 250);
  const docs = useQuery({
    queryKey: ["documents", "picker", q],
    queryFn: ({ signal }) => listDocuments(client, signal, { q, limit: 100 }),
    enabled: open,
    staleTime: 15_000,
  });
  const rows: DocumentSummary[] = (docs.data?.documents ?? []).filter(
    (d) => d.document_id !== null && d.chunk_count > 0,
  );
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent data-testid="library-picker">
        <DialogHeader>
          <DialogTitle>{LIBRARY_PICKER_TITLE}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <Input
          type="search"
          autoFocus
          aria-label={LIBRARY_PICKER_SEARCH}
          placeholder={`${LIBRARY_PICKER_SEARCH}…`}
          value={text}
          maxLength={200}
          onChange={(e) => setText(e.target.value)}
          className="pointer-coarse:min-h-[44px]"
        />
        <div className="max-h-[50vh] min-h-24 overflow-y-auto" aria-live="polite">
          {docs.isError ? (
            <p role="alert" className="m-0 text-sm text-destructive">
              {LIBRARY_PICKER_ERROR}
            </p>
          ) : docs.isPending ? (
            <p role="status" className="m-0 text-sm text-muted-foreground">
              Loading…
            </p>
          ) : rows.length === 0 ? (
            <p className="m-0 text-sm text-muted-foreground">{LIBRARY_PICKER_EMPTY}</p>
          ) : (
            <ul className="m-0 flex list-none flex-col gap-0.5 p-0" role="list">
              {rows.map((d) => (
                <li key={d.document_id}>
                  <Button
                    type="button"
                    variant="ghost"
                    title={d.display_name}
                    className="h-auto min-h-9 w-full justify-start gap-2 whitespace-normal px-2 py-1.5 text-left font-normal pointer-coarse:min-h-[44px]"
                    onClick={() => {
                      onPick(d.document_id as number);
                      onOpenChange(false);
                    }}
                  >
                    <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                    <span className="min-w-0 flex-1 truncate text-sm">{d.display_name}</span>
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
