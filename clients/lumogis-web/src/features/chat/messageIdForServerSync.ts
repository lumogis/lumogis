// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Map client-side chat message ids (e.g. ``u_<uuid>``) to UUIDs accepted by
// ``POST /api/v1/conversations/{id}/messages``.
//
// LUM-994: only the one-time upload of a tab's old threads (`legacyThreadUpload.ts`)
// still writes through that route. Chat turns are saved by Core inside
// ``POST /api/v1/chat/completions``, with ids the page mints itself.

import { randomUuid } from "../../util/uuid";

const UUID_RE =
  /[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}/i;

/** Return a UUID string suitable for server transcript append (LUM-162). */
export function messageIdForServerSync(clientMessageId: string): string {
  const match = clientMessageId.match(UUID_RE);
  if (match) {
    return match[0].toLowerCase();
  }
  return randomUuid();
}
