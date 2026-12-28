// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Email group on the Search page. A single message has no page of its own, so every row opens
// the Email page's search on the same words.

import { useQuery } from "@tanstack/react-query";
import { Mail } from "lucide-react";

import { useAuth } from "../../auth/AuthProvider";
import { ApiError } from "../../api/client";
import { MIN_SEARCH_CHARS, searchEmail, type EmailSearchHit } from "../../api/emailSearch";
import { Row, RowList } from "../../components/page/RowList";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { formatDateTime } from "../../util/formatTimestamp";
import { searchTerm } from "../capture/useNotesSearch";
import { collapseProjections } from "../email/triage";
import { GroupError, HINT, SearchGroup, ShowAllLink } from "./SearchGroup";

export function EmailSearchGroup({ query, limit }: { query: string; limit: number }): JSX.Element {
  const { client } = useAuth();
  const online = useOnlineStatus();
  const typed = searchTerm(query);
  const term = [...typed].length >= MIN_SEARCH_CHARS ? typed : "";
  const search = useQuery({
    queryKey: ["email", "search", term, limit],
    queryFn: () => searchEmail(client, term, { limit }),
    enabled: term !== "" && online,
  });
  const hits = search.data ? (collapseProjections(search.data.hits) as EmailSearchHit[]) : [];
  const to = `/email?${new URLSearchParams({ q: term }).toString()}`;

  let body: JSX.Element;
  if (!term) body = <p className={HINT}>Type at least {MIN_SEARCH_CHARS} letters to search email.</p>;
  else if (!online) body = <p className={HINT} role="status">Email can be searched when you&apos;re online.</p>;
  else if (search.isError)
    body = (
      <GroupError
        message={
          search.error instanceof ApiError && search.error.status === 429
            ? "Email search is busy, try again in a moment."
            : "Email couldn't be searched right now."
        }
        onRetry={() => void search.refetch()}
      />
    );
  else if (search.isPending) body = <p className={HINT} role="status">Searching email…</p>;
  else if (hits.length === 0) body = <p className={HINT}>No email matches.</p>;
  else
    body = (
      <>
        <RowList aria-label="Matching email">
          {hits.map((hit) => (
            <Row
              key={hit.signal_id}
              to={to}
              icon={Mail}
              title={hit.title || "(no subject)"}
              wrapDescription
              description={
                <>
                  <span className="block">
                    {[
                      hit.from_display || hit.from_addr,
                      hit.published_at ? formatDateTime(hit.published_at, { withTime: false }) : null,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                  {hit.snippet ? <span className="line-clamp-2">{hit.snippet}</span> : null}
                </>
              }
            />
          ))}
        </RowList>
        <ShowAllLink to={to}>Show all in Email</ShowAllLink>
      </>
    );

  return (
    <SearchGroup title="Email" label="Email results">
      {body}
    </SearchGroup>
  );
}
