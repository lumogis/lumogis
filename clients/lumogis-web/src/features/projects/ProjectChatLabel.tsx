// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "In project X" under a chat's top bar (LUM-1040), linking to the project page. It shows
// nothing when the projects list has not loaded, failed, or no longer holds the id: never an id.

import { FolderOpen } from "lucide-react";
import { Link } from "react-router-dom";

import type { ApiClient } from "../../api/client";
import { useProjects } from "./useProjects";

export function ProjectChatLabel({
  client,
  projectId,
}: {
  client: ApiClient;
  projectId: string | null;
}): JSX.Element | null {
  const projects = useProjects(client);
  if (projectId === null) return null;
  const project = projects.data?.find((p) => p.project_id === projectId);
  if (project === undefined) return null;
  return (
    <p className="m-0 flex items-center justify-center gap-1.5 px-3 pb-1 text-xs text-muted-foreground" data-testid="chat-project-label">
      <FolderOpen className="size-3.5" aria-hidden="true" />
      <span>In project</span>
      <Link
        to={`/chat/projects/${encodeURIComponent(project.project_id)}`}
        className="font-medium text-foreground underline-offset-2 hover:underline focus-visible:ring-3 focus-visible:ring-ring"
      >
        {project.name}
      </Link>
    </p>
  );
}
