// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1146 — the folders of one mailbox: questions about folders that were already
// there or could not be made (`questions`), and the folder of each category and label
// with the mail still in the folders of earlier versions (`folders`).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ApiError } from "../../api/client";
import {
  getAvailableFolders,
  getEmailOrganize,
  getMailboxFolders,
  moveOldFolders,
  setMailboxFolder,
  type MailboxFolder,
} from "../../api/emailSources";
import { getTaxonomy } from "../../api/meEmailLabels";
import { useAuth } from "../../auth/AuthProvider";

function saveFailure(e: unknown): string {
  const code = e instanceof ApiError ? e.code : undefined;
  if (code === "bad_folder") return "That name can't be used for a folder. Choose another one.";
  if (code === "rate_limited") return "Too many changes at once. Wait a minute and try again.";
  return "Could not save. Try again.";
}

/** A new name, or one of the mailbox's own folders. */
function FolderEditor({
  sourceId,
  name,
  path,
  busy,
  onSave,
  onCancel,
}: {
  sourceId: string;
  name: string;
  path: string;
  busy: boolean;
  onSave: (path: string, existing: boolean) => void;
  onCancel: () => void;
}): JSX.Element {
  const { client } = useAuth();
  const [typed, setTyped] = useState(path);
  const [picked, setPicked] = useState("");
  const availableQ = useQuery({
    queryKey: ["email-folders-available", sourceId],
    queryFn: () => getAvailableFolders(client, sourceId),
  });
  const available = availableQ.data?.folders ?? [];

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (typed.trim()) onSave(typed.trim(), false);
  };

  return (
    <form className="grid w-full gap-2 rounded-lg border p-3" onSubmit={submit}>
      <div className="flex flex-wrap items-end gap-2">
        <Label className="grid min-w-0 flex-1 basis-48 gap-1.5">
          New folder for {name}
          <Input value={typed} autoFocus onChange={(e) => setTyped(e.target.value)} />
        </Label>
        <Button type="submit" variant="outline" disabled={busy || !typed.trim()}>
          Make this folder
        </Button>
      </div>
      {availableQ.isError ? (
        <p className="m-0 text-sm text-muted-foreground">
          Could not reach your mailbox to list its folders. You can still type a name.
        </p>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Select value={picked} onValueChange={(v) => setPicked(String(v ?? ""))}>
            <SelectTrigger
              aria-label={`A folder from your mailbox for ${name}`}
              className="min-w-0 flex-1 basis-48"
            >
              <SelectValue
                placeholder={
                  availableQ.isPending ? "Loading your folders…" : "Or pick one you already have"
                }
              />
            </SelectTrigger>
            <SelectContent>
              {available.map((f) => (
                <SelectItem key={f} value={f}>
                  {f}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            type="button"
            variant="outline"
            disabled={busy || !picked}
            onClick={() => onSave(picked, true)}
          >
            Use this folder
          </Button>
        </div>
      )}
      <div>
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

export function EmailFolders({
  sourceId,
  show,
}: {
  sourceId: string;
  show: "questions" | "folders";
}): JSX.Element | null {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [editing, setEditing] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sawMove, setSawMove] = useState(false);
  // A question was open since that move, so the mail left behind may have waited for it.
  const [asked, setAsked] = useState(false);
  const list = show === "folders";

  const foldersQ = useQuery({
    queryKey: ["email-folders", sourceId],
    queryFn: () => getMailboxFolders(client, sourceId),
  });
  const taxQ = useQuery({
    queryKey: ["email-labels", "taxonomy"],
    queryFn: () => getTaxonomy(client),
  });
  const organizeQ = useQuery({
    queryKey: ["email-organize", sourceId],
    queryFn: () => getEmailOrganize(client, sourceId),
    enabled: list,
    refetchInterval: (q) => (q.state.data?.old_folder_moving ? 15000 : false),
  });
  const moving = !!organizeQ.data?.old_folder_moving;
  const oldMails = organizeQ.data?.old_folder_mails ?? 0;
  useEffect(() => {
    if (moving) {
      setSawMove(true);
      setAsked(false);
    }
    // A move can end with a new question.
    else void qc.invalidateQueries({ queryKey: ["email-folders", sourceId] });
  }, [moving, qc, sourceId]);

  const saveM = useMutation({
    mutationFn: (v: { slug: string; path: string; existing: boolean }) =>
      setMailboxFolder(client, sourceId, v.slug, { path: v.path, existing: v.existing }),
    onSuccess: () => {
      setError(null);
      setEditing(null);
      void qc.invalidateQueries({ queryKey: ["email-folders", sourceId] });
      void qc.invalidateQueries({ queryKey: ["email-cleanup", sourceId] });
    },
    onError: (e) => setError(saveFailure(e)),
  });
  const moveM = useMutation({
    mutationFn: () => moveOldFolders(client, sourceId),
    onSuccess: () => {
      setError(null);
      void qc.invalidateQueries({ queryKey: ["email-organize", sourceId] });
    },
    onError: (e) => setError(saveFailure(e)),
  });

  const nameOf = (slug: string) =>
    taxQ.data?.categories.find((c) => c.slug === slug)?.label ?? "this mail";
  const folders = foldersQ.data?.folders ?? [];
  const waiting = folders.filter((f) => f.status === "ask" || f.status === "refused");
  const questions = list ? [] : waiting;
  const settled = list ? folders.filter((f) => !waiting.includes(f)) : [];
  const questionOpen = waiting.length > 0;
  useEffect(() => {
    if (questionOpen && !moving) setAsked(true);
  }, [questionOpen, moving]);
  const showOld = list && (moving || oldMails > 0);
  const failed = list && foldersQ.isError && !foldersQ.data;
  if (!questions.length && !settled.length && !showOld && !failed && !error) return null;

  const open = (slug: string) => {
    setError(null);
    setEditing(slug);
  };
  const editor = (f: MailboxFolder) =>
    editing === f.slug ? (
      <FolderEditor
        sourceId={sourceId}
        name={nameOf(f.slug)}
        path={f.path}
        busy={saveM.isPending}
        onSave={(path, existing) => saveM.mutate({ slug: f.slug, path, existing })}
        onCancel={() => setEditing(null)}
      />
    ) : null;

  return (
    <div data-testid={`email-folders-${show}`} className="grid gap-3 text-sm">
      {questions.map((f) => (
        <div
          key={f.slug}
          data-folder-question={f.slug}
          className="grid gap-2 rounded-lg border p-3"
        >
          <p className="m-0 break-words font-medium">
            {f.status === "ask"
              ? `Your mailbox already has a folder ${f.path}. Use it?`
              : `Your mailbox did not accept a folder called ${f.path}.`}
          </p>
          <p className="m-0 text-muted-foreground">
            Mail for {nameOf(f.slug)} stays in your inbox until you answer.
          </p>
          <div className="flex flex-wrap gap-2">
            {f.status === "ask" && (
              <Button
                type="button"
                disabled={saveM.isPending}
                onClick={() => saveM.mutate({ slug: f.slug, path: f.path, existing: true })}
              >
                Use it
              </Button>
            )}
            <Button type="button" variant="outline" onClick={() => open(f.slug)}>
              Use another name
            </Button>
          </div>
          {editor(f)}
        </div>
      ))}

      {settled.length > 0 && (
        <div className="grid gap-1">
          <h4 className="m-0 text-sm font-medium">Folders</h4>
          <ul role="list" className="m-0 grid list-none gap-1 p-0">
            {settled.map((f) => (
              <li key={f.slug} data-folder={f.slug} className="flex flex-wrap items-center gap-2">
                <span className="grid min-w-0 flex-1 break-words">
                  <span>{nameOf(f.slug)}</span>
                  <span className="text-muted-foreground">Folder: {f.path}</span>
                </span>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`Change folder for ${nameOf(f.slug)}`}
                  onClick={() => open(f.slug)}
                >
                  Change
                </Button>
                {editor(f)}
              </li>
            ))}
          </ul>
          <p className="m-0 text-muted-foreground">
            Mail that is already filed stays where it is when you change a folder.
          </p>
        </div>
      )}

      {showOld && (
        <div data-testid="old-folders" className="grid gap-2">
          {moving ? (
            <p role="status" className="m-0">
              Lumogis is moving your mail out of the old Lumogis folders. It goes on at each mail
              check.
            </p>
          ) : (
            <>
              <p className="m-0">
                {!sawMove || (asked && !questionOpen)
                  ? `${oldMails} ${oldMails === 1 ? "mail is" : "mails are"} still in the old Lumogis folders.`
                  : questionOpen
                    ? `${oldMails} ${oldMails === 1 ? "mail was" : "mails were"} not moved. Answer the folder question above, then try again.`
                    : `${oldMails} ${oldMails === 1 ? "mail" : "mails"} could not be found, you may have moved them yourself.`}
              </p>
              <div>
                <Button
                  type="button"
                  variant="outline"
                  disabled={moveM.isPending}
                  onClick={() => moveM.mutate()}
                >
                  Move them to the new ones
                </Button>
              </div>
              <p className="m-0 text-muted-foreground">
                Undo still works. If paperless or another program reads the old folders, point it at
                the new ones first.
              </p>
            </>
          )}
        </div>
      )}

      {failed && <p className="m-0 text-muted-foreground">Could not load your folders.</p>}
      {error && (
        <p role="alert" className="m-0 text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
