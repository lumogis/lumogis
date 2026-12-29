// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The one sentence that says why two entries are connected (LUM-196). It sits
// outside the two components that show it (the list and the map) so neither
// imports the other.

import type { EntityConnection } from "../../api/search";
import { formatMentionDate, mentionCountsSentence } from "./EntityMentions";

/**
 * "Together in 2 documents and 1 chat · last found 3 Dec 2026". The date is when
 * Lumogis recorded the two entries together, not an event date, so the words say so.
 */
export function connectionWhyLine(c: Pick<EntityConnection, "shared" | "last_shared_at">): string {
  const counts = mentionCountsSentence({ ...c.shared, ai_tool: 0 }).replace(
    /, ([^,]*)$/,
    " and $1",
  );
  const when = c.last_shared_at ? ` · last found ${formatMentionDate(c.last_shared_at)}` : "";
  return `Together in ${counts}${when}`;
}
