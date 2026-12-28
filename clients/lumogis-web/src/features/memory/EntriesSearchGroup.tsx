// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Entries group on the Search page: entries by name or other name. Each row opens the entry's
// page, where it can be edited and shared.

import { useQuery } from "@tanstack/react-query";
import { BookOpen } from "lucide-react";
import { useState } from "react";

import { useAuth } from "../../auth/AuthProvider";
import { isEntityShared, kgSearch } from "../../api/search";
import { Row, RowList } from "../../components/page/RowList";
import { Badge } from "../../components/ui/badge";
import { Checkbox } from "../../components/ui/checkbox";
import { Label } from "../../components/ui/label";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { GroupError, HINT, SearchGroup, ShowAllButton } from "./SearchGroup";

export function EntriesSearchGroup({
  query,
  limit,
  onShowAll,
}: {
  query: string;
  limit: number;
  onShowAll?: () => void;
}): JSX.Element {
  const { client } = useAuth();
  const [sharedOnly, setSharedOnly] = useState(false);
  const online = useOnlineStatus();
  const term = query.trim();
  // The All view asks for twice what it shows, so the household filter has something to filter.
  const asked = onShowAll ? limit * 2 : limit;
  const search = useQuery({
    queryKey: ["kg", "search", term, asked],
    queryFn: ({ signal }) => kgSearch(client, term, asked, signal),
    enabled: term !== "" && online,
  });
  const all = search.data?.entities ?? [];
  const matching = sharedOnly ? all.filter((e) => isEntityShared(e.share_status)) : all;
  const shown = matching.slice(0, limit);
  // A full answer may have shared entries further down, past what was asked for.
  const sharedMayFollow = sharedOnly && all.length >= asked;
  return (
    <SearchGroup title="Entries" label="Entry results">
      <div className="flex items-center gap-2">
        <Checkbox
          id="search-shared-only"
          checked={sharedOnly}
          onCheckedChange={(checked) => setSharedOnly(checked === true)}
          aria-label="Shared with household"
        />
        <Label htmlFor="search-shared-only" className="font-normal pointer-coarse:min-h-[44px]">
          Shared with household
        </Label>
      </div>
      {!online ? (
        <p className={HINT} role="status">Entries can be searched when you&apos;re online.</p>
      ) : search.isError ? (
        <GroupError message="Entries couldn't be searched right now." onRetry={() => void search.refetch()} />
      ) : search.isPending ? (
        <p className={HINT} role="status">Searching entries…</p>
      ) : shown.length === 0 ? (
        <p className={HINT}>
          {sharedMayFollow
            ? "No shared entries among the first results."
            : sharedOnly && all.length > 0
              ? "No shared entries."
              : "No entries match."}
        </p>
      ) : (
        <RowList aria-label="Matching entries">
          {shown.map((entity) => (
            <Row
              key={entity.entity_id}
              to={`/entities/${encodeURIComponent(entity.entity_id)}`}
              icon={BookOpen}
              title={entity.name}
              description={entity.type ?? undefined}
              badge={
                isEntityShared(entity.share_status) ? (
                  <Badge variant="secondary" aria-label="Shared with household">
                    Shared
                  </Badge>
                ) : undefined
              }
            />
          ))}
        </RowList>
      )}
      {onShowAll && (matching.length >= limit || sharedMayFollow) ? <ShowAllButton onClick={onShowAll}>Show all entries</ShowAllButton> : null}
    </SearchGroup>
  );
}
