// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Documents group on the Search page: one row per document, found by name, by what is in it,
// or both. Each row opens its document.

import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

import { useAuth } from "../../auth/AuthProvider";
import { searchDocuments, type DocumentSearchHit } from "../../api/documents";
import { HighlightedText } from "../../components/HighlightedText";
import { Row, RowList } from "../../components/page/RowList";
import { Badge } from "../../components/ui/badge";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { searchTerm } from "../capture/useNotesSearch";
import { errorCodeOf } from "../chat/useChatSearch";
import { ORIGIN_ICONS, originLabel, originOf } from "../documents/documentOrigin";
import { documentsQueryKey } from "../documents/useDocuments";
import { GroupError, HINT, SearchGroup, ShowAllButton } from "./SearchGroup";

/** The most one search returns; past it the member adds a word. */
export const SEARCH_DOCUMENTS_MAX = 50;

export interface DocumentsSearchGroupProps {
  /** The Search page's debounced words. */
  query: string;
  limit: number;
  projectId?: string;
  /** Set on the All view: narrows the page to documents. */
  onShowAll?: () => void;
  onProjectGone(): void;
}

function HitRow({ hit }: { hit: DocumentSearchHit }): JSX.Element {
  const origin = originLabel(hit.file_path);
  const who = hit.scope === "shared" ? "Shared with the household" : hit.scope === "system" ? "Built in" : null;
  const inProjects = hit.projects.length > 0 ? `In project: ${hit.projects.map((p) => p.name).join(", ")}` : null;
  const facts = [who, inProjects].filter(Boolean).join(" · ");
  return (
    <Row
      to={`/documents/${hit.document_id}`}
      icon={ORIGIN_ICONS[originOf(hit.file_path)]}
      title={<HighlightedText text={hit.display_name} spans={hit.name_highlights} />}
      badge={origin ? <Badge variant="outline">{origin}</Badge> : undefined}
      wrapDescription
      description={
        hit.excerpt || facts ? (
          <>
            {hit.excerpt ? (
              <span className="line-clamp-3">
                <HighlightedText text={hit.excerpt} spans={hit.highlights} />
              </span>
            ) : null}
            {facts ? <span className="block">{facts}</span> : null}
          </>
        ) : undefined
      }
    />
  );
}

export function DocumentsSearchGroup({ query, limit, projectId, onShowAll, onProjectGone }: DocumentsSearchGroupProps): JSX.Element {
  const { client } = useAuth();
  const online = useOnlineStatus();
  const term = searchTerm(query);
  const search = useQuery({
    queryKey: [...documentsQueryKey, "search", term, limit, projectId ?? null],
    queryFn: ({ signal }) => searchDocuments(client, { q: term, limit, projectId }, signal),
    enabled: term !== "" && online,
  });
  const gone = errorCodeOf(search.error) === "project_not_found";
  useEffect(() => {
    if (gone) onProjectGone();
  }, [gone, onProjectGone]);
  const hits = search.data?.hits ?? [];

  let body: JSX.Element;
  if (!term) body = <p className={HINT}>Type at least 2 letters to search documents.</p>;
  else if (!online) body = <p className={HINT} role="status">Documents can be searched when you&apos;re online.</p>;
  else if (search.isError)
    body = <GroupError message="Documents couldn't be searched right now." onRetry={() => void search.refetch()} />;
  else if (search.isPending) body = <p className={HINT} role="status">Searching documents…</p>;
  else
    body = (
      <>
        {search.data.degraded ? <p className={HINT} role="status">Searching file names only for now.</p> : null}
        {hits.length === 0 ? <p className={HINT}>No documents match.</p> : null}
        {hits.length > 0 ? (
          <RowList aria-label="Matching documents">
            {hits.map((hit) => (
              <HitRow key={hit.document_id} hit={hit} />
            ))}
          </RowList>
        ) : null}
        {onShowAll && hits.length >= limit ? <ShowAllButton onClick={onShowAll}>Show all documents</ShowAllButton> : null}
        {!onShowAll && hits.length >= SEARCH_DOCUMENTS_MAX ? (
          <p className={HINT}>Showing the first {SEARCH_DOCUMENTS_MAX}. Add a word to narrow it down.</p>
        ) : null}
      </>
    );

  return (
    <SearchGroup title="Documents" label="Document results">
      {body}
    </SearchGroup>
  );
}
