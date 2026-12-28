// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Ask about this document" (LUM-1030): a new saved chat with a Library document attached and
// ready in the composer. The document page navigates to `/chat` with this router state, and
// `ChatPage` attaches the document by id. This module is the one place the state's shape and
// the document id parser live.

import type { NavigateFunction } from "react-router-dom";

/** Router state `/chat` reads: a new chat, with this Library document attached. */
export interface ChatAttachDocumentState {
  newChat: true;
  attachDocumentId: number;
}

/** The largest `file_index.id` Core accepts (a Postgres int4); a bigger one is a 422 there. */
const MAX_DOCUMENT_ID = 2147483647;

/** A `:documentId` address part as a document id, or null when it is not a plain positive id. */
export function parseDocumentId(raw: string | undefined): number | null {
  if (raw === undefined || !/^[1-9]\d{0,9}$/.test(raw)) return null;
  const id = Number(raw);
  return id <= MAX_DOCUMENT_ID ? id : null;
}

export function navigateToChatWithDocument(navigate: NavigateFunction, documentId: number): void {
  const state: ChatAttachDocumentState = { newChat: true, attachDocumentId: documentId };
  void navigate("/chat", { state });
}
