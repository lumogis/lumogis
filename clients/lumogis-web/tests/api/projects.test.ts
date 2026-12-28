// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it, vi } from "vitest";
import type { ApiClient } from "../../src/api/client";
import { listDocuments } from "../../src/api/documents";
import { listConversations, moveToProject, searchConversations } from "../../src/api/conversations";
import {
  addProjectFile,
  createProject,
  deleteProject,
  listProjectFiles,
  listProjects,
  removeProjectFile,
  shareProject,
  unshareProject,
  updateProject,
} from "../../src/api/projects";

function fakeClient() {
  return {
    getJson: vi.fn().mockResolvedValue({ projects: [], files: [], conversations: [], results: [], documents: [] }),
    postJson: vi.fn().mockResolvedValue({}),
    putJson: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue(undefined),
  };
}
const as = (c: ReturnType<typeof fakeClient>) => c as unknown as ApiClient;

describe("projects api", () => {
  it("calls the documented paths", async () => {
    const c = fakeClient();
    await listProjects(as(c));
    await createProject(as(c), { name: "Bath", instructions: "x" });
    await updateProject(as(c), "p 1", { name: "Kitchen" });
    await shareProject(as(c), "p1");
    await unshareProject(as(c), "p1");
    await listProjectFiles(as(c), "p1");
    await addProjectFile(as(c), "p1", 7);
    await removeProjectFile(as(c), "p1", "f1");
    await deleteProject(as(c), "p1");
    expect(c.getJson.mock.calls.map((a) => a[0])).toEqual([
      "/api/v1/projects",
      "/api/v1/projects/p1/files",
    ]);
    expect(c.postJson.mock.calls.map((a) => a[0])).toEqual([
      "/api/v1/projects",
      "/api/v1/projects/p1/share",
      "/api/v1/projects/p1/files",
    ]);
    expect(c.postJson.mock.calls[2][1]).toEqual({ document_id: 7 });
    expect(c.putJson.mock.calls[0][0]).toBe("/api/v1/projects/p%201");
    expect(c.delete.mock.calls.map((a) => a[0])).toEqual([
      "/api/v1/projects/p1/share",
      "/api/v1/projects/p1/files/f1",
      "/api/v1/projects/p1",
    ]);
  });

  it("sends project_id only when asked", async () => {
    const c = fakeClient();
    await listConversations(as(c), { section: "mine", projectId: "p1" });
    await searchConversations(as(c), { q: "roof", projectId: "p1" });
    await searchConversations(as(c), { q: "roof" });
    expect(c.getJson.mock.calls[0][0]).toContain("project_id=p1");
    expect(c.getJson.mock.calls[1][0]).toContain("project_id=p1");
    expect(c.getJson.mock.calls[2][0]).not.toContain("project_id");
  });

  it("moves a chat in and out", async () => {
    const c = fakeClient();
    await moveToProject(as(c), "c1", "p1");
    await moveToProject(as(c), "c1", null);
    expect(c.putJson.mock.calls.map((a) => a[1])).toEqual([{ project_id: "p1" }, { project_id: null }]);
  });

  it("asks the Library for a name search", async () => {
    const c = fakeClient();
    await listDocuments(as(c), undefined, { q: " bath ", limit: 100 });
    await listDocuments(as(c));
    expect(c.getJson.mock.calls[0][0]).toBe("/api/v1/documents?limit=100&q=bath");
    expect(c.getJson.mock.calls[1][0]).toBe("/api/v1/documents");
  });
});
