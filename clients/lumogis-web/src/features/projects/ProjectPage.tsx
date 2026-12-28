// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A project's own page at `/chat/projects/:projectId` (LUM-1040). It is its own route element,
// not a mode of the chat page: no thread, no composer, no drop zone, no pending chat. It mounts
// the chat list itself (the shell's sidebar slot, or the Chats drawer on a phone) with handlers
// that only navigate.
//
// The owner renames the project, writes its instructions (at most 2,000 characters), adds
// Library files, shares it with the household and deletes it. Other members read the
// instructions and the files they can open. A project is a boundary for chat memory: its chats
// remember each other and nothing else, and no other chat remembers them.

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { FileText, FolderOpen, Plus, Trash2, Users } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate, useParams, Link } from "react-router-dom";

import { ErrorAlert } from "@/components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { describeError, type DescribedError } from "@/copy/errors";
import { notifyDone, notifySaved } from "@/copy/feedback";

import { InfoTip } from "@/components/page/InfoTip";

import { useShellState } from "../../api/meShell";
import { pageDocs } from "../../copy/helpDocs";
import { listConversations } from "../../api/conversations";
import {
  MAX_PROJECT_FILES,
  MAX_PROJECT_INSTRUCTIONS_CHARS,
  MAX_PROJECT_NAME_CHARS,
  addProjectFile,
  deleteProject,
  removeProjectFile,
  shareProject,
  unshareProject,
  updateProject,
  type Project,
} from "../../api/projects";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { useChatsInSidebar, useSidebarSlot } from "../../components/shell/SidebarSlot";
import { useDebounced } from "../../hooks/useDebounced";
import { searchTerm } from "../capture/useNotesSearch";
import { ChatListPanel } from "../chat/ConversationSidebar";
import { ChatSearchResults } from "../chat/ChatSearchResults";
import { ChatsDrawer } from "../chat/ChatsDrawer";
import { LibraryPicker } from "../chat/LibraryPicker";
import { chatHref } from "../chat/useChatSearch";
import { conversationSectionQueryKey, getLastOpenConversationId, setLastOpenConversationId } from "../chat/useConversations";
import {
  ADD_FROM_LIBRARY,
  ALL_PROJECTS,
  CHATS_HEADING,
  DELETE_PROJECT,
  DELETE_WARNING,
  FILES_HEADING,
  FILE_GONE_OTHER,
  FILE_GONE_OWNER,
  FILE_NOT_SHARED,
  INSTRUCTIONS_HINT,
  INSTRUCTIONS_LABEL,
  NEW_CHAT_IN_PROJECT,
  NO_CHATS,
  PROJECT_ERRORS,
  PROJECT_INTRO,
  PROJECT_UNAVAILABLE,
  SEARCH_PROJECT_LINK,
  SEARCH_PROJECT_PLACEHOLDER,
  SHARED_MARK,
  SHARE_OFF_WARNING,
  SHARE_SWITCH_LABEL,
} from "./copy";
import { invalidateProjects, projectErrorCode, useProjectFiles, useProjects } from "./useProjects";

const PAGE_SIZE = 50;

function describeProjectError(err: unknown, action: string): DescribedError {
  const code = projectErrorCode(err);
  const known = code ? PROJECT_ERRORS[code] : undefined;
  return known ? { message: known, details: null, code, status: null } : describeError(err, { action });
}

export function ProjectPage(): JSX.Element {
  const { projectId = "" } = useParams<{ projectId: string }>();
  const { client } = useAuth();
  const signedIn = useUser();
  const shell = useShellState();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const sidebarSlot = useSidebarSlot();
  const chatsInSidebar = useChatsInSidebar();
  const [chatsOpen, setChatsOpen] = useState(false);
  const [listSearch, setListSearch] = useState<string | null>(null);
  useEffect(() => {
    if (chatsInSidebar) setChatsOpen(false);
  }, [chatsInSidebar]);

  const projects = useProjects(client);
  const project = useMemo<Project | undefined>(
    () => projects.data?.find((p) => p.project_id === projectId),
    [projects.data, projectId],
  );
  // A project the list does not hold (it may have been deleted, or never shared with this member) reads as not available.
  const missing = projects.isSuccess && project === undefined;
  const [error, setError] = useState<DescribedError | null>(null);

  const openChat = (id: string, href?: string): void => {
    setChatsOpen(false);
    void navigate(href ?? `/chat/${encodeURIComponent(id)}`);
  };
  const renderChatList = (variant: "sidebar" | "drawer") => (
    <ChatListPanel
      variant={variant}
      client={client}
      activeId={null}
      temporaryActive={false}
      onOpen={(id) => openChat(id)}
      onDeleted={(id) => {
        if (getLastOpenConversationId() === id) setLastOpenConversationId(null);
      }}
      onNewChat={() => {
        setChatsOpen(false);
        void navigate("/chat", { state: { newChat: true } });
      }}
      onTemporaryChat={() => {
        setChatsOpen(false);
        void navigate("/chat/temporary");
      }}
      search={listSearch}
      onSearchChange={setListSearch}
      onOpenResult={(hit) => openChat(hit.conversation_id, chatHref(hit))}
      onOpenProject={(id) => {
        setChatsOpen(false);
        void navigate(`/chat/projects/${encodeURIComponent(id)}`);
      }}
      activeProjectId={projectId}
      accountLabel={shell?.account_label ?? signedIn?.email ?? undefined}
      onAccount={() => {
        setChatsOpen(false);
        void navigate("/settings/profile");
      }}
    />
  );

  return (
    <div className="relative flex h-full min-h-0" data-testid="project-page" data-slot="project-page">
      {sidebarSlot !== null && chatsInSidebar ? createPortal(renderChatList("sidebar"), sidebarSlot) : null}
      <section aria-label="Project" className="flex min-w-0 flex-1 flex-col">
        {chatsInSidebar ? null : (
          <header className="flex items-center gap-2 px-2 py-2">
            <ChatsDrawer open={chatsOpen} onOpenChange={setChatsOpen}>
              {renderChatList("drawer")}
            </ChatsDrawer>
          </header>
        )}
        <div className="min-h-0 flex-1 overflow-y-auto overscroll-y-contain">
          <div className="mx-auto flex w-full max-w-(--lumogis-page-w) flex-col gap-6 px-1 py-4">
            {projects.isPending ? (
              <LoadingPlaceholder>
                <SkeletonText lines={3} />
              </LoadingPlaceholder>
            ) : projects.isError ? (
              <ErrorAlert error={describeError(projects.error, { action: "load the project" })} />
            ) : missing || project === undefined ? (
              <p role="alert" className="m-0 text-sm" data-testid="project-unavailable">
                {PROJECT_UNAVAILABLE}
              </p>
            ) : (
              <ProjectBody
                key={project.project_id}
                project={project}
                onError={setError}
                error={error}
                onDeleted={() => {
                  void invalidateProjects(qc);
                  void navigate("/chat", { replace: true, state: { newChat: true } });
                }}
                onNewChat={() => void navigate("/chat", { state: { newChat: true, projectId: project.project_id } })}
                onOpenChat={openChat}
              />
            )}
          </div>
        </div>
      </section>
    </div>
  );
}

function ProjectBody({
  project,
  error,
  onError,
  onDeleted,
  onNewChat,
  onOpenChat,
}: {
  project: Project;
  error: DescribedError | null;
  onError(e: DescribedError | null): void;
  onDeleted(): void;
  onNewChat(): void;
  onOpenChat(id: string, href?: string): void;
}): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const owner = project.is_owner;
  const [name, setName] = useState(project.name);
  const [instructions, setInstructions] = useState(project.instructions);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [confirm, setConfirm] = useState<"delete" | "unshare" | null>(null);
  const files = useProjectFiles(client, project.project_id);

  useEffect(() => setName(project.name), [project.name]);
  useEffect(() => setInstructions(project.instructions), [project.instructions]);

  const save = useMutation({
    mutationFn: (body: { name?: string; instructions?: string }) => updateProject(client, project.project_id, body),
    onSuccess: async () => {
      await invalidateProjects(qc);
      notifySaved("Project");
    },
    onError: (err) => onError(describeProjectError(err, "save the project")),
  });
  const share = useMutation({
    mutationFn: (on: boolean) => (on ? shareProject(client, project.project_id) : unshareProject(client, project.project_id)),
    onSuccess: async () => {
      setConfirm(null);
      await invalidateProjects(qc);
    },
    onError: (err) => onError(describeProjectError(err, "change who can use the project")),
  });
  const del = useMutation({
    mutationFn: () => deleteProject(client, project.project_id),
    onSuccess: () => {
      notifyDone("Project deleted.");
      onDeleted();
    },
    onError: (err) => onError(describeProjectError(err, "delete the project")),
  });
  const addFile = useMutation({
    mutationFn: (documentId: number) => addProjectFile(client, project.project_id, documentId),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ["projects"] });
    },
    onError: (err) => onError(describeProjectError(err, "add the file")),
  });
  const removeFile = useMutation({
    mutationFn: (fileId: string) => removeProjectFile(client, project.project_id, fileId),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ["projects"] });
    },
    onError: (err) => onError(describeProjectError(err, "remove the file")),
  });

  const nameDirty = name.trim() !== project.name && name.trim() !== "";
  const instructionsDirty = instructions !== project.instructions;
  const shared = project.scope === "shared";

  return (
    <>
      <div className="flex flex-col gap-3">
        <div className="flex items-start gap-2">
          <span aria-hidden="true" className="mt-2 text-muted-foreground">
            {shared ? <Users className="size-5" /> : <FolderOpen className="size-5" />}
          </span>
          <InfoTip about="projects" docs={pageDocs("chat")}>
            {PROJECT_INTRO}
          </InfoTip>
          {owner ? (
            <form
              className="flex min-w-0 flex-1 items-center gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (!nameDirty) return;
                onError(null);
                save.mutate({ name: name.trim() });
              }}
            >
              <Input
                aria-label="Project name"
                value={name}
                maxLength={MAX_PROJECT_NAME_CHARS}
                onChange={(e) => setName(e.target.value)}
                className="min-w-0 flex-1 text-lg font-medium pointer-coarse:min-h-[44px]"
              />
              {nameDirty ? (
                <Button type="submit" size="sm" disabled={save.isPending}>
                  Save name
                </Button>
              ) : null}
            </form>
          ) : (
            <h1 className="m-0 min-w-0 flex-1 truncate text-lg font-medium">
              {project.name} <span className="text-xs text-muted-foreground">{SHARED_MARK}</span>
            </h1>
          )}
        </div>
        <ErrorAlert error={error} className="text-xs" />
        {owner ? (
          <div className="flex flex-col gap-1">
            <label className="flex items-center gap-3 text-sm">
              <Switch
                checked={shared}
                disabled={share.isPending}
                aria-label={SHARE_SWITCH_LABEL}
                onCheckedChange={(on) => {
                  onError(null);
                  if (on) share.mutate(true);
                  else setConfirm("unshare");
                }}
              />
              {SHARE_SWITCH_LABEL}
            </label>
            {confirm === "unshare" ? (
              <div role="alertdialog" aria-label="Stop sharing" className="flex flex-col gap-2 rounded-md border border-border p-3 text-sm">
                <p className="m-0">{SHARE_OFF_WARNING}</p>
                <div className="flex gap-2">
                  <Button type="button" size="sm" disabled={share.isPending} onClick={() => share.mutate(false)}>
                    Stop sharing
                  </Button>
                  <Button type="button" size="sm" variant="ghost" onClick={() => setConfirm(null)}>
                    Cancel
                  </Button>
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
        <Link
          to={`/search?project=${encodeURIComponent(project.project_id)}`}
          className="inline-flex min-h-9 items-center self-start text-sm text-accent-text underline underline-offset-2 pointer-coarse:min-h-[44px]"
        >
          {SEARCH_PROJECT_LINK}
        </Link>
      </div>

      <section className="flex flex-col gap-2" aria-labelledby="project-instructions-h">
        <h2 id="project-instructions-h" className="m-0 text-sm font-medium">
          {INSTRUCTIONS_LABEL}
        </h2>
        <p className="m-0 text-xs text-muted-foreground">{INSTRUCTIONS_HINT}</p>
        {owner ? (
          <>
            <Textarea
              aria-label={INSTRUCTIONS_LABEL}
              value={instructions}
              rows={5}
              maxLength={MAX_PROJECT_INSTRUCTIONS_CHARS}
              onChange={(e) => setInstructions(e.target.value)}
            />
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground" aria-live="polite">
                {instructions.length} / {MAX_PROJECT_INSTRUCTIONS_CHARS}
              </span>
              <Button
                type="button"
                size="sm"
                disabled={!instructionsDirty || save.isPending}
                onClick={() => {
                  onError(null);
                  save.mutate({ instructions });
                }}
              >
                Save instructions
              </Button>
            </div>
          </>
        ) : (
          <p className="m-0 whitespace-pre-wrap text-sm" data-testid="project-instructions-text">
            {project.instructions || "No instructions."}
          </p>
        )}
      </section>

      <section className="flex flex-col gap-2" aria-labelledby="project-files-h">
        <div className="flex items-center justify-between gap-2">
          <h2 id="project-files-h" className="m-0 text-sm font-medium">
            {FILES_HEADING}
          </h2>
          {owner ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={(files.data?.length ?? 0) >= MAX_PROJECT_FILES}
              onClick={() => setPickerOpen(true)}
            >
              <Plus aria-hidden="true" />
              {ADD_FROM_LIBRARY}
            </Button>
          ) : null}
        </div>
        {files.isError ? <ErrorAlert error={describeError(files.error, { action: "load the files" })} /> : null}
        <ul className="m-0 flex list-none flex-col gap-1 p-0" role="list" data-testid="project-files">
          {(files.data ?? []).map((f) => (
            <li key={f.id} className="flex flex-col gap-0.5 rounded-md border border-border px-2 py-1.5">
              <div className="flex items-center gap-2">
                <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                <span className="min-w-0 flex-1 truncate text-sm">
                  {f.available
                    ? f.filename
                    : owner
                      ? `${f.filename ?? ""} — ${FILE_GONE_OWNER}`
                      : FILE_GONE_OTHER}
                </span>
                {owner ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    aria-label={`Remove ${f.filename ?? "file"}`}
                    disabled={removeFile.isPending}
                    onClick={() => removeFile.mutate(f.id)}
                  >
                    <Trash2 className="size-4" aria-hidden="true" />
                  </Button>
                ) : null}
              </div>
              {owner && shared && f.available && f.household_can_read === false ? (
                <p className="m-0 text-xs text-muted-foreground">{FILE_NOT_SHARED}</p>
              ) : null}
            </li>
          ))}
        </ul>
        {files.isSuccess && files.data.length === 0 ? (
          <p className="m-0 text-xs text-muted-foreground">No files yet.</p>
        ) : null}
      </section>

      <ProjectChats projectId={project.project_id} onNewChat={onNewChat} onOpenChat={onOpenChat} />

      {owner ? (
        <section className="flex flex-col gap-2 border-t border-border pt-4">
          {confirm === "delete" ? (
            <div role="alertdialog" aria-label={DELETE_PROJECT} className="flex flex-col gap-2 text-sm">
              <p className="m-0">{DELETE_WARNING}</p>
              <div className="flex gap-2">
                <Button type="button" size="sm" variant="destructive" disabled={del.isPending} onClick={() => del.mutate()}>
                  {DELETE_PROJECT}
                </Button>
                <Button type="button" size="sm" variant="ghost" onClick={() => setConfirm(null)}>
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <Button type="button" variant="ghost" className="self-start text-destructive" onClick={() => setConfirm("delete")}>
              <Trash2 aria-hidden="true" />
              {DELETE_PROJECT}
            </Button>
          )}
        </section>
      ) : null}

      {pickerOpen ? (
        <LibraryPicker
          client={client}
          open
          onOpenChange={setPickerOpen}
          description="This file is read in every chat in the project."
          onPick={(id) => {
            onError(null);
            addFile.mutate(id);
          }}
        />
      ) : null}
    </>
  );
}

/** The project's own chats, a search of this project (or all projects) and "New chat". */
function ProjectChats({
  projectId,
  onNewChat,
  onOpenChat,
}: {
  projectId: string;
  onNewChat(): void;
  onOpenChat(id: string, href?: string): void;
}): JSX.Element {
  const { client } = useAuth();
  const [text, setText] = useState("");
  const [allProjects, setAllProjects] = useState(false);
  const term = searchTerm(useDebounced(text, 250));
  const list = useInfiniteQuery({
    queryKey: [...conversationSectionQueryKey("mine"), "project", projectId],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam, signal }) =>
      listConversations(client, { section: "mine", projectId, limit: PAGE_SIZE, cursor: pageParam }, signal),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const rows = list.data?.pages.flatMap((p) => p.conversations) ?? [];
  return (
    <section className="flex flex-col gap-2" aria-labelledby="project-chats-h">
      <div className="flex items-center justify-between gap-2">
        <h2 id="project-chats-h" className="m-0 text-sm font-medium">
          {CHATS_HEADING}
        </h2>
        <Button type="button" size="sm" onClick={onNewChat}>
          <Plus aria-hidden="true" />
          {NEW_CHAT_IN_PROJECT}
        </Button>
      </div>
      <div className="flex items-center gap-2">
        <Input
          type="search"
          aria-label="Words to find in chats"
          placeholder={allProjects ? "Search all your chats…" : SEARCH_PROJECT_PLACEHOLDER}
          value={text}
          maxLength={200}
          onChange={(e) => setText(e.target.value)}
          className="min-w-0 flex-1 pointer-coarse:min-h-[44px]"
        />
        <Button
          type="button"
          variant={allProjects ? "default" : "outline"}
          size="sm"
          aria-pressed={allProjects}
          onClick={() => setAllProjects((v) => !v)}
        >
          {ALL_PROJECTS}
        </Button>
      </div>
      {term !== "" ? (
        <ChatSearchResults
          client={client}
          term={term}
          pageSize={20}
          projectId={allProjects ? undefined : projectId}
          onOpen={(hit) => onOpenChat(hit.conversation_id, chatHref(hit))}
        />
      ) : list.isError ? (
        <ErrorAlert error={describeError(list.error, { action: "load the chats" })} />
      ) : rows.length === 0 && !list.isPending ? (
        <p className="m-0 text-sm text-muted-foreground">{NO_CHATS}</p>
      ) : (
        <ul className="m-0 flex list-none flex-col gap-0.5 p-0" role="list" data-testid="project-chats">
          {rows.map((c) => (
            <li key={c.conversation_id}>
              <Button
                type="button"
                variant="ghost"
                title={c.title}
                className="h-auto min-h-9 w-full justify-start px-2 py-1.5 text-left font-normal pointer-coarse:min-h-[44px]"
                onClick={() => onOpenChat(c.conversation_id)}
              >
                <span className="min-w-0 flex-1 truncate text-sm">{c.title}</span>
              </Button>
            </li>
          ))}
        </ul>
      )}
      {term === "" && list.hasNextPage ? (
        <Button type="button" variant="ghost" size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      ) : null}
    </section>
  );
}
