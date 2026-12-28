// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Projects (LUM-1040): groups of chats with their own Library files and instructions. Wire
// types are pinned against `orchestrator/models/api_v1.py` (`ProjectOut`, `ProjectFileOut`)
// and `routes/api_v1/projects.py`. Owner identity is never on the wire: `is_owner` is enough.

import type { ApiClient } from "./client";

export type ProjectScope = "personal" | "shared";

export interface Project {
  project_id: string;
  name: string;
  instructions: string;
  scope: ProjectScope;
  is_owner: boolean;
  /** The caller's own chats in it. */
  chat_count: number;
  file_count: number;
  created_at: string;
  updated_at: string;
}

export interface ProjectFile {
  /** The link's id (use it to remove the file). */
  id: string;
  /** The id of the Library copy THIS reader can open; null when they cannot. */
  document_id: number | null;
  /** The live name; for a file the owner cannot open any more, the name they picked; else null. */
  filename: string | null;
  kind: "image" | "document";
  available: boolean;
  /** Owner only: a shared copy of the document exists. Null for other members. */
  household_can_read: boolean | null;
}

export const MAX_PROJECT_NAME_CHARS = 80;
export const MAX_PROJECT_INSTRUCTIONS_CHARS = 2000;
export const MAX_PROJECT_FILES = 20;

const base = "/api/v1/projects";
const one = (id: string) => `${base}/${encodeURIComponent(id)}`;

export async function listProjects(client: ApiClient, signal?: AbortSignal): Promise<Project[]> {
  const res = await client.getJson<{ projects: Project[] }>(base, { signal });
  return res.projects;
}

export function getProject(client: ApiClient, id: string, signal?: AbortSignal): Promise<Project> {
  return client.getJson<Project>(one(id), { signal });
}

export function createProject(
  client: ApiClient,
  body: { name: string; instructions?: string },
): Promise<Project> {
  return client.postJson<typeof body, Project>(base, body);
}

export function updateProject(
  client: ApiClient,
  id: string,
  body: { name?: string; instructions?: string },
): Promise<Project> {
  return client.putJson<typeof body, Project>(one(id), body);
}

export async function deleteProject(client: ApiClient, id: string): Promise<void> {
  await client.delete(one(id));
}

export function shareProject(client: ApiClient, id: string): Promise<Project> {
  return client.postJson<Record<string, never>, Project>(`${one(id)}/share`, {});
}

export function unshareProject(client: ApiClient, id: string): Promise<Project> {
  return client.delete<Project>(`${one(id)}/share`);
}

export async function listProjectFiles(
  client: ApiClient,
  id: string,
  signal?: AbortSignal,
): Promise<ProjectFile[]> {
  const res = await client.getJson<{ files: ProjectFile[] }>(`${one(id)}/files`, { signal });
  return res.files;
}

export function addProjectFile(
  client: ApiClient,
  id: string,
  documentId: number,
): Promise<ProjectFile> {
  return client.postJson<{ document_id: number }, ProjectFile>(`${one(id)}/files`, {
    document_id: documentId,
  });
}

export async function removeProjectFile(
  client: ApiClient,
  id: string,
  fileId: string,
): Promise<void> {
  await client.delete(`${one(id)}/files/${encodeURIComponent(fileId)}`);
}
