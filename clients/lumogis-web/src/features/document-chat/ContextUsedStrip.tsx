// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import type { DocumentCitationDTO } from "../../api/chat";
import { formatPageRange } from "../chat/sourceNames";

export interface ContextUsedStripProps {
  citations: DocumentCitationDTO[];
}

function formatChunkIndices(citations: DocumentCitationDTO[]): string {
  const parts: string[] = [];
  for (const c of citations) {
    if (c.chunk_index === null || c.chunk_index === undefined) continue;
    // LUM-972: the chunk's page (range) when known: "3 (p. 2)", "7 (pp. 4–5)".
    const page = formatPageRange(c.page_start, c.page_end);
    parts.push(page === null ? String(c.chunk_index) : `${c.chunk_index} (${page})`);
  }
  if (parts.length === 0) return "—";
  return parts.join(", ");
}

export function ContextUsedStrip({ citations }: ContextUsedStripProps): JSX.Element | null {
  if (citations.length === 0) return null;
  return (
    <p className="m-0 text-xs text-muted-foreground" data-testid="context-used-strip">
      Context used: chunks {formatChunkIndices(citations)}
    </p>
  );
}
