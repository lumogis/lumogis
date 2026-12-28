// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Move to project…" (LUM-1040): the chat's current project is marked; "No project" takes
// the chat out. A chat in a project remembers only the project's chats (chat memory).

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, FolderOpen } from "lucide-react";
import { useState } from "react";

import { ErrorAlert } from "@/components/page/ErrorAlert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { describeError } from "@/copy/errors";
import { notifyDone } from "@/copy/feedback";

import type { ApiClient } from "../../api/client";
import { moveToProject, type ConversationSummary } from "../../api/conversations";
import { MOVE_TO_PROJECT, NO_PROJECT, PROJECT_ERRORS, SHARED_MARK } from "./copy";
import { invalidateProjects, projectErrorCode, useProjects } from "./useProjects";

export interface MoveToProjectDialogProps {
  client: ApiClient;
  chat: ConversationSummary;
  onOpenChange(open: boolean): void;
}

export function MoveToProjectDialog({ client, chat, onOpenChange }: MoveToProjectDialogProps): JSX.Element {
  const qc = useQueryClient();
  const projects = useProjects(client);
  const [error, setError] = useState<ReturnType<typeof describeError> | null>(null);
  const move = useMutation({
    mutationFn: (projectId: string | null) => moveToProject(client, chat.conversation_id, projectId),
    onSuccess: async (_res, projectId) => {
      await invalidateProjects(qc);
      notifyDone(projectId === null ? "Chat taken out of its project." : "Chat moved into the project.");
      onOpenChange(false);
    },
    onError: (err) => {
      const code = projectErrorCode(err);
      const known = code ? PROJECT_ERRORS[code] : undefined;
      setError(known ? { message: known, details: null, code, status: null } : describeError(err, { action: "move the chat" }));
    },
  });
  const current = chat.project_id ?? null;
  const row = (key: string, label: string, id: string | null, shared = false) => (
    <li key={key}>
      <Button
        type="button"
        variant="ghost"
        aria-current={current === id ? "true" : undefined}
        disabled={move.isPending || current === id}
        className="h-auto min-h-[44px] w-full justify-start gap-2 px-2 text-left font-normal"
        onClick={() => {
          setError(null);
          move.mutate(id);
        }}
      >
        {current === id ? <Check className="size-4" aria-hidden="true" /> : <FolderOpen className="size-4 text-muted-foreground" aria-hidden="true" />}
        <span className="min-w-0 flex-1 truncate">{label}</span>
        {shared ? <span className="text-xs text-muted-foreground">{SHARED_MARK}</span> : null}
      </Button>
    </li>
  );
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent data-testid="move-to-project">
        <DialogHeader>
          <DialogTitle>{MOVE_TO_PROJECT.replace("…", "")}</DialogTitle>
          <DialogDescription>
            A chat in a project remembers only that project&apos;s chats.
          </DialogDescription>
        </DialogHeader>
        <ErrorAlert error={error} className="text-xs" />
        {projects.isError ? (
          <p role="alert" className="m-0 text-sm text-destructive">
            Your projects couldn&apos;t be loaded right now.
          </p>
        ) : (
          <ul className="m-0 flex max-h-[50vh] list-none flex-col gap-0.5 overflow-y-auto p-0" role="list">
            {row("none", NO_PROJECT, null)}
            {(projects.data ?? []).map((p) => row(p.project_id, p.name, p.project_id, p.scope === "shared"))}
          </ul>
        )}
      </DialogContent>
    </Dialog>
  );
}
