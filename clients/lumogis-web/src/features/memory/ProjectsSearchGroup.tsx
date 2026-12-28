// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Projects group on the Search page: projects whose name holds every typed word, filtered in
// the browser from the full list. With nothing typed it shows the first few.

import { FolderOpen, Users } from "lucide-react";

import { useAuth } from "../../auth/AuthProvider";
import { Row, RowList } from "../../components/page/RowList";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { useProjects } from "../projects/useProjects";
import { GroupError, HINT, SearchGroup, ShowAllButton } from "./SearchGroup";

export function ProjectsSearchGroup({
  query,
  limit,
  onShowAll,
}: {
  query: string;
  limit?: number;
  onShowAll?: () => void;
}): JSX.Element {
  const { client } = useAuth();
  const projects = useProjects(client);
  const online = useOnlineStatus();
  const words = query.toLocaleLowerCase().split(/\s+/u).filter(Boolean);
  const found = (projects.data ?? []).filter((p) => words.every((w) => p.name.toLocaleLowerCase().includes(w)));
  const shown = found.slice(0, limit);
  return (
    <SearchGroup title="Projects" label="Project results">
      {!online && !projects.data ? (
        <p className={HINT} role="status">
          {words.length > 0 ? "Projects can be searched when you're online." : "Your projects can be shown when you're online."}
        </p>
      ) : projects.isError ? (
        <GroupError message="Projects couldn't be loaded right now." onRetry={() => void projects.refetch()} />
      ) : projects.isPending ? (
        <p className={HINT} role="status">Loading projects…</p>
      ) : shown.length === 0 ? (
        <p className={HINT}>{words.length > 0 ? "No projects match." : "No projects yet."}</p>
      ) : (
        <RowList aria-label="Matching projects">
          {shown.map((p) => (
            <Row
              key={p.project_id}
              to={`/chat/projects/${encodeURIComponent(p.project_id)}`}
              icon={p.scope === "shared" ? Users : FolderOpen}
              title={p.name}
              description={p.scope === "shared" ? "Shared with the household" : undefined}
            />
          ))}
        </RowList>
      )}
      {onShowAll && found.length > shown.length ? <ShowAllButton onClick={onShowAll}>Show all projects</ShowAllButton> : null}
    </SearchGroup>
  );
}
