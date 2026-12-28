// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Server state for projects (LUM-1040) as TanStack Query hooks. Like the chat queries, these
// keys are NOT in the persistence allowlist: a project's name and instructions never reach disk.

import { useQuery, type QueryClient } from "@tanstack/react-query";

import type { ApiClient } from "../../api/client";
import { ApiError } from "../../api/client";
import { listProjectFiles, listProjects, type Project, type ProjectFile } from "../../api/projects";
import { conversationsQueryKey } from "../chat/useConversations";

export const projectsQueryKey = ["projects"] as const;
export const projectFilesQueryKey = (projectId: string) =>
  [...projectsQueryKey, "files", projectId] as const;

export function useProjects(client: ApiClient) {
  return useQuery<Project[], Error>({
    queryKey: projectsQueryKey,
    queryFn: ({ signal }) => listProjects(client, signal),
    staleTime: 30_000,
  });
}

export function useProjectFiles(client: ApiClient, projectId: string) {
  return useQuery<ProjectFile[], Error>({
    queryKey: projectFilesQueryKey(projectId),
    queryFn: ({ signal }) => listProjectFiles(client, projectId, signal),
  });
}

/** After a project changes, its chats' labels and counts change too. */
export function invalidateProjects(qc: QueryClient): Promise<void> {
  return Promise.all([
    qc.invalidateQueries({ queryKey: projectsQueryKey }),
    qc.invalidateQueries({ queryKey: conversationsQueryKey }),
  ]).then(() => undefined);
}

/** The `error` code of a Core error body, when there is one. */
export function projectErrorCode(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null;
  try {
    const body = JSON.parse(err.detail) as { detail?: { error?: unknown } };
    const code = body?.detail?.error;
    return typeof code === "string" ? code : null;
  } catch {
    return null;
  }
}
