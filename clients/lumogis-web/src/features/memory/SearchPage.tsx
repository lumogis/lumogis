// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One search over documents, chats, notes, projects, entries and email. Each kind is its own group
// with its own request and is never ranked with the others. Two filters narrow the page: the kind
// and the project. Words and filters live in the URL (`/search?q=…&kind=…&project=…`, replaced,
// not pushed), so Back from an opened result returns to the same search. With nothing typed the
// page shows the latest items. Only shown groups send requests.

import { pageDocs } from "../../copy/helpDocs";
import { help } from "../../copy/help";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";

import { Link, useSearchParams } from "react-router-dom";

import { useAuth } from "../../auth/AuthProvider";
import { listSources } from "../../api/emailSources";
import { Input } from "../../components/ui/input";
import { PageHeader } from "../../components/page/PageHeader";
import { useUrlWords } from "../../hooks/useUrlWords";
import { NotesSearchGroup, SEARCH_NOTES_SHOWN } from "../capture/NotesSearchGroup";
import { NOTES_PAGE_SIZE } from "../capture/useNotesList";
import { isEmailActivated } from "../email/activation";
import { invalidateProjects, useProjects } from "../projects/useProjects";
import { ChatsSearchGroup, SEARCH_CHATS_SHOWN } from "./ChatsSearchGroup";
import { DocumentsSearchGroup, SEARCH_DOCUMENTS_MAX } from "./DocumentsSearchGroup";
import { EmailSearchGroup } from "./EmailSearchGroup";
import { EntriesSearchGroup } from "./EntriesSearchGroup";
import { ProjectsSearchGroup } from "./ProjectsSearchGroup";
import { RecentItems } from "./RecentItems";
import { SearchFilters } from "./SearchFilters";
import { HINT } from "./SearchGroup";
import { kindFrom, PROJECT_KINDS, projectFrom, SEARCH_KINDS, type SearchKind } from "./searchFilters";

/** Rows per group on the All view. */
const SHOWN = 5;

export function SearchPage(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const { raw, setRaw, query } = useUrlWords();

  // The same query the app shell uses to show the Email page.
  const sources = useQuery({ queryKey: ["email", "sources"], queryFn: () => listSources(client) });
  const emailActive = sources.data ? isEmailActivated(sources.data.sources) : sources.isError ? false : undefined;

  const addressProject = projectFrom(params);
  // A project found to be gone stops filtering at once: the address changes in a React
  // transition, and until then nothing may ask for that project again.
  const [goneProject, setGoneProject] = useState<string | null>(null);
  const projectId = addressProject === goneProject ? null : addressProject;
  const asked = kindFrom(params);
  const kinds = SEARCH_KINDS.map((k) => k.value).filter(
    (k) =>
      (projectId === null || PROJECT_KINDS.includes(k)) &&
      // While the mailboxes are still loading, an address that asks for email keeps it.
      (k !== "email" || emailActive === true || (emailActive === undefined && asked === "email")),
  );
  const kind = kinds.includes(asked) ? asked : "all";
  const shows = (k: SearchKind): boolean => (kind === "all" ? kinds.includes(k) : kind === k);

  const setFilter = useCallback(
    (name: "kind" | "project", value: string | null) => {
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (value === null || value === "all") next.delete(name);
          else next.set(name, value);
          return next;
        },
        { replace: true },
      );
    },
    [setParams],
  );

  const projects = useProjects(client);
  const onProjectGone = useCallback(() => {
    if (addressProject !== null) setGoneProject(addressProject);
  }, [addressProject]);
  // In an effect, so the groups have left the gone project's queries before these are refetched.
  useEffect(() => {
    if (goneProject !== null) void invalidateProjects(qc);
  }, [goneProject, qc]);
  useEffect(() => {
    if (addressProject !== null && addressProject === goneProject) setFilter("project", null);
  }, [addressProject, goneProject, setFilter]);
  const unknownProject =
    projectId !== null &&
    projects.isSuccess &&
    !projects.isFetching &&
    !projects.data.some((p) => p.project_id === projectId);
  useEffect(() => {
    if (unknownProject) onProjectGone();
  }, [unknownProject, onProjectGone]);

  const showAll = (k: SearchKind): (() => void) | undefined =>
    kind === "all" ? () => setFilter("kind", k) : undefined;

  return (
    <section aria-label="Search">
      <PageHeader
        title="Search"
        info={help.search.about}
        docs={pageDocs("search")}
        description={
          <Link to="/entities" className="text-accent-text underline underline-offset-2">
            Browse what Lumogis knows →
          </Link>
        }
      />
      <Input
        type="text"
        className="mb-3"
        placeholder="Search documents, chats, notes and more…"
        value={raw}
        onChange={(e) => setRaw(e.target.value)}
        aria-label="Search query"
        autoComplete="off"
        spellCheck={false}
      />
      <SearchFilters
        kind={kind}
        kinds={kinds}
        onKind={(k) => setFilter("kind", k)}
        projects={projects.data ?? []}
        projectId={projectId}
        onProject={(id) => {
          setGoneProject(null);
          setFilter("project", id);
        }}
      />
      {goneProject !== null ? (
        <p className={`${HINT} mb-4`} role="status">
          That project is no longer available.
        </p>
      ) : null}

      <div className="flex min-w-0 flex-col gap-6">
        {!query.trim() ? (
          projectId !== null ? (
            <p className={HINT}>Type to search this project&apos;s files and chats.</p>
          ) : kind === "email" ? (
            <p className={HINT}>Type to search your email.</p>
          ) : (
            <RecentItems shows={shows} />
          )
        ) : (
          <>
            {shows("documents") ? (
              <DocumentsSearchGroup
                query={query}
                limit={kind === "all" ? SHOWN : SEARCH_DOCUMENTS_MAX}
                projectId={projectId ?? undefined}
                onShowAll={showAll("documents")}
                onProjectGone={onProjectGone}
              />
            ) : null}
            {shows("chats") ? (
              <ChatsSearchGroup
                query={query}
                projectId={projectId ?? undefined}
                pageSize={kind === "all" ? SEARCH_CHATS_SHOWN : 20}
                paged={kind === "chats"}
                // The chat list has no project filter, so in a project "Show all" stays here.
                onShowAll={projectId !== null ? showAll("chats") : undefined}
                onProjectGone={onProjectGone}
              />
            ) : null}
            {shows("notes") ? (
              <NotesSearchGroup query={query} limit={kind === "all" ? SEARCH_NOTES_SHOWN : NOTES_PAGE_SIZE} />
            ) : null}
            {shows("projects") ? (
              <ProjectsSearchGroup
                query={query}
                limit={kind === "all" ? SHOWN : undefined}
                onShowAll={showAll("projects")}
              />
            ) : null}
            {shows("entries") ? (
              <EntriesSearchGroup query={query} limit={kind === "all" ? SHOWN : 50} onShowAll={showAll("entries")} />
            ) : null}
            {shows("email") && emailActive === true ? (
              <EmailSearchGroup query={query} limit={kind === "all" ? SHOWN : 50} />
            ) : null}
          </>
        )}
      </div>
    </section>
  );
}
