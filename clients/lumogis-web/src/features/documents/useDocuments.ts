// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// React Query hooks for document library (LUM-160).

import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, type ApiClient } from "../../api/client";
import {
  deleteDocument,
  downloadOriginal,
  getDocument,
  listDocuments,
  publishDocument,
  reingestDocument,
  unpublishDocument,
  type DocumentDetail,
  type DocumentSummary,
  type ShareStatus,
} from "../../api/documents";
import { listUnreadFiles } from "../../api/unreadFiles";

export const documentsQueryKey = ["documents"] as const;

// A share is mid-flight (poll for progress) while sharing/unsharing.
function isShareTransient(status: ShareStatus | undefined): boolean {
  return status === "sharing" || status === "unsharing";
}

/**
 * `pollWhileBusy` (default true): re-fetch every 2 s while a row is indexing or mid-share.
 * Chat only needs "is there any row" (LUM-853), so it passes `false`; `/documents` keeps polling.
 */
export function useDocuments(client: ApiClient, options: { pollWhileBusy?: boolean } = {}) {
  const pollWhileBusy = options.pollWhileBusy ?? true;
  return useQuery({
    queryKey: documentsQueryKey,
    queryFn: () => listDocuments(client),
    refetchInterval: (q) => {
      if (!pollWhileBusy) return false;
      const docs = q.state.data?.documents ?? [];
      const busy = docs.some(
        (d) => d.status === "indexing" || isShareTransient(d.share_status),
      );
      return busy ? 2000 : false;
    },
  });
}

export const LIBRARY_PAGE_SIZE = 50;

/** The Library's list, a page at a time, searched by name and filtered on the server. */
export function useDocumentPages(client: ApiClient, { q, shared }: { q: string; shared: boolean }) {
  return useInfiniteQuery({
    queryKey: [...documentsQueryKey, "pages", q, shared],
    queryFn: ({ pageParam, signal }) =>
      listDocuments(client, signal, { q, shared, offset: pageParam, limit: LIBRARY_PAGE_SIZE }),
    initialPageParam: 0,
    getNextPageParam: (last, _all, offset) => (last.has_more ? offset + LIBRARY_PAGE_SIZE : undefined),
    refetchInterval: (query) => {
      const busy = query.state.data?.pages.some((p) =>
        p.documents.some((d) => d.status === "indexing" || isShareTransient(d.share_status)),
      );
      return busy ? 2000 : false;
    },
  });
}

export function useDocument(client: ApiClient, documentId: number | null) {
  return useQuery({
    queryKey: [...documentsQueryKey, documentId] as const,
    queryFn: () => getDocument(client, documentId!),
    enabled: documentId !== null && documentId > 0,
    refetchInterval: (q) => {
      const d = q.state.data;
      return d?.status === "indexing" || isShareTransient(d?.share_status)
        ? 2000
        : false;
    },
  });
}

export function useDownloadOriginal(client: ApiClient) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ documentId, fallbackName }: { documentId: number; fallbackName: string }) =>
      downloadOriginal(client, documentId, fallbackName),
    // Without this an offline click waits for the connection and says nothing.
    networkMode: "always",
    // A 404 means the file or the document is gone: read the page again so it says so.
    // Not on other errors: after a lost connection that read fails too.
    onError: (error, { documentId }) => {
      if (error instanceof ApiError && error.status === 404) {
        void qc.invalidateQueries({ queryKey: [...documentsQueryKey, documentId] });
      }
    },
  });
}

export function useDeleteDocument(client: ApiClient) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (documentId: number) => deleteDocument(client, documentId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: documentsQueryKey });
    },
  });
}

export function useReingestDocument(client: ApiClient) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ documentId, force }: { documentId: number; force?: boolean }) =>
      reingestDocument(client, documentId, { force }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: documentsQueryKey });
    },
  });
}

export function useShareDocument(client: ApiClient) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (documentId: number) => publishDocument(client, documentId),
    onSuccess: (_res, documentId) => {
      void qc.invalidateQueries({ queryKey: documentsQueryKey });
      void qc.invalidateQueries({
        queryKey: [...documentsQueryKey, documentId] as const,
      });
    },
  });
}

export function useUnshareDocument(client: ApiClient) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (documentId: number) => unpublishDocument(client, documentId),
    onSuccess: (_res, documentId) => {
      void qc.invalidateQueries({ queryKey: documentsQueryKey });
      void qc.invalidateQueries({
        queryKey: [...documentsQueryKey, documentId] as const,
      });
    },
  });
}

export function shareStatusLabel(status: ShareStatus | undefined): string {
  switch (status) {
    case "sharing":
      return "Sharing…";
    case "shared":
      return "Shared";
    case "unsharing":
      return "Unsharing…";
    case "partial":
      return "Shared (finishing)";
    case "personal":
    default:
      return "Personal";
  }
}

export function statusLabel(status: DocumentSummary["status"]): string {
  switch (status) {
    case "indexing":
      return "Indexing";
    case "indexed":
      return "Indexed";
    case "failed":
      return "Failed";
    default:
      return status;
  }
}

export type { DocumentDetail, DocumentSummary };

/** Under the documents key, so whatever refreshes the Library refreshes this too. */
export function useUnreadFiles(client: ApiClient, limit: number) {
  return useQuery({
    queryKey: [...documentsQueryKey, "unread", limit],
    queryFn: ({ signal }) => listUnreadFiles(client, limit, signal),
    placeholderData: keepPreviousData, // the list stays while a longer one loads
  });
}
