// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The old document chat address (`/documents/:documentId/chat`, LUM-175) is kept for good
// (LUM-1030): it opens a new saved chat with that document attached, the same as "Ask about
// this document". An id that does not parse opens a plain new chat.

import { Navigate, useParams } from "react-router-dom";

import { parseDocumentId, type ChatAttachDocumentState } from "../chat/attachDocument";

export function DocumentChatRedirect(): JSX.Element {
  const { documentId } = useParams<{ documentId: string }>();
  const id = parseDocumentId(documentId);
  const state: ChatAttachDocumentState | { newChat: true } =
    id === null ? { newChat: true } : { newChat: true, attachDocumentId: id };
  return <Navigate to="/chat" replace state={state} />;
}
