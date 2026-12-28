// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The "Projects" block of the chat list (LUM-1040): each project the member can see, and
// "New project". The list is above Pinned. Handlers come from the page, so this works on
// the chat page and the project page alike.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FolderOpen, Plus, Users } from "lucide-react";
import { useState, type FormEvent } from "react";

import { ErrorAlert } from "@/components/page/ErrorAlert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { describeError } from "@/copy/errors";
import { cn } from "@/lib/utils";

import type { ApiClient } from "../../api/client";
import { createProject, MAX_PROJECT_NAME_CHARS } from "../../api/projects";
import { NEW_PROJECT, PROJECT_INTRO, PROJECT_ERRORS, PROJECTS_HEADING, SHARED_MARK } from "./copy";
import { invalidateProjects, projectErrorCode, useProjects } from "./useProjects";

export interface ProjectsSectionProps {
  client: ApiClient;
  /** The open project (from the URL), marked in the list. */
  activeProjectId?: string | null;
  onOpenProject(projectId: string): void;
}

function NewProjectDialog({
  client,
  onCreated,
  onOpenChange,
}: {
  client: ApiClient;
  onCreated(projectId: string): void;
  onOpenChange(open: boolean): void;
}): JSX.Element {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [error, setError] = useState<ReturnType<typeof describeError> | null>(null);
  const create = useMutation({
    mutationFn: () => createProject(client, { name: name.trim() }),
    onSuccess: async (project) => {
      await invalidateProjects(qc);
      onOpenChange(false);
      onCreated(project.project_id);
    },
    onError: (err) => {
      const code = projectErrorCode(err);
      const known = code ? PROJECT_ERRORS[code] : undefined;
      setError(known ? { message: known, details: null, code, status: null } : describeError(err, { action: "create the project" }));
    },
  });
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    if (name.trim() === "" || create.isPending) return;
    setError(null);
    create.mutate();
  };
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent data-testid="new-project-dialog">
        <DialogHeader>
          <DialogTitle>{NEW_PROJECT}</DialogTitle>
          <DialogDescription>{PROJECT_INTRO}</DialogDescription>
        </DialogHeader>
        <form className="flex flex-col gap-3" onSubmit={submit}>
          <Input
            autoFocus
            aria-label="Project name"
            placeholder="Renovating the bathroom"
            value={name}
            maxLength={MAX_PROJECT_NAME_CHARS}
            onChange={(e) => setName(e.target.value)}
            className="pointer-coarse:min-h-[44px]"
          />
          <ErrorAlert error={error} className="text-xs" />
          <Button type="submit" disabled={name.trim() === "" || create.isPending}>
            Create project
          </Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function ProjectsSection({
  client,
  activeProjectId = null,
  onOpenProject,
}: ProjectsSectionProps): JSX.Element {
  const projects = useProjects(client);
  const [creating, setCreating] = useState(false);
  const items = projects.data ?? [];
  return (
    <section className="flex flex-col gap-0.5" data-testid="projects-section" aria-label={PROJECTS_HEADING}>
      <div className="flex items-center justify-between gap-2 px-2 pt-1">
        <h2 className="m-0 text-xs font-medium tracking-wide text-muted-foreground uppercase">{PROJECTS_HEADING}</h2>
        <Button
          type="button"
          variant="ghost"
          size="xs"
          className="h-auto gap-1 px-1 py-0.5 text-xs text-muted-foreground pointer-coarse:min-h-[44px]"
          onClick={() => setCreating(true)}
        >
          <Plus className="size-3.5" aria-hidden="true" />
          {NEW_PROJECT}
        </Button>
      </div>
      {projects.isError ? (
        <p role="status" className="m-0 px-2 text-xs text-muted-foreground">
          Projects couldn&apos;t be loaded right now.
        </p>
      ) : null}
      <ul className="m-0 flex list-none flex-col gap-0.5 p-0" role="list">
        {items.map((p) => (
          <li key={p.project_id}>
            <Button
              type="button"
              variant="ghost"
              title={p.name}
              aria-current={p.project_id === activeProjectId ? "true" : undefined}
              data-testid={`project-row-${p.project_id}`}
              className={cn(
                "h-auto min-h-9 w-full justify-start gap-2 px-2 py-1.5 text-left font-normal pointer-coarse:min-h-[44px]",
                p.project_id === activeProjectId && "bg-accent-soft text-accent-text",
              )}
              onClick={() => onOpenProject(p.project_id)}
            >
              <span aria-hidden="true" className="shrink-0 text-muted-foreground">
                {p.scope === "shared" ? <Users className="size-4" /> : <FolderOpen className="size-4" />}
              </span>
              <span className="min-w-0 flex-1 truncate text-sm">{p.name}</span>
              {p.scope === "shared" ? <span className="text-xs text-muted-foreground">{SHARED_MARK}</span> : null}
            </Button>
          </li>
        ))}
      </ul>
      {creating ? (
        <NewProjectDialog client={client} onCreated={onOpenProject} onOpenChange={(open) => setCreating(open)} />
      ) : null}
    </section>
  );
}
