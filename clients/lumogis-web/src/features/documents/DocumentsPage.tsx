// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Document library list page (LUM-160).

import { pageDocs } from "../../copy/helpDocs";
import { help } from "../../copy/help";
import { useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import type { UploadDestination } from "../../api/ingest";
import { useShellQuery } from "../../api/meShell";
import { useAuth } from "../../auth/AuthProvider";
import { EmptyState } from "../../components/page/EmptyState";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageHeader } from "../../components/page/PageHeader";
import { Row, RowList } from "../../components/page/RowList";
import { SegmentedControl } from "../../components/SegmentedControl";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { useUrlWords } from "../../hooks/useUrlWords";
import { ORIGIN_ICONS, originLabel, originOf } from "./documentOrigin";
import { rowFacts } from "./documentRow";
import { humanizeStoredName } from "../../util/humanizeStoredName";
import { useDocumentPages, useUnreadFiles } from "./useDocuments";
import { useDocumentsSseInvalidation } from "./useDocumentsSseInvalidation";
import { useOnboardingArrivalFocus } from "../onboarding/useOnboardingArrivalFocus";
import { DocumentUploadPanel } from "./DocumentUploadPanel";
import { FamilyFolderHint } from "./FamilyFolderHint";
import { UnreadFilesList } from "./UnreadFilesList";
import { namesList } from "../../util/namesList";

const HEADER_PROPS = {
  title: "Library",
  description: "Your documents, what Lumogis found in them, and who can see them.",
  info: help.library.about,
  docs: pageDocs("library"),
};

const UNREAD_STEP = 200;
/** The most the server sends. */
const UNREAD_MAX = 10_000;

export function DocumentsPage(): JSX.Element {
  const { client, tokens, user } = useAuth();
  const [params, setParams] = useSearchParams();
  const { raw, setRaw, query } = useUrlWords();
  const q = query.trim();
  const shell = useShellQuery();
  const familyWith = (shell.state === "ready" ? shell.flags.family_with : undefined) ?? [];
  // While the shell loads the address counts, so nothing jumps.
  const shared =
    params.get("show") === "shared" && (shell.state === "loading" || familyWith.length > 0);
  // A picked destination holds until the tab changes; the tab sets the default.
  const [picked, setPicked] = useState<{ shared: boolean; value: UploadDestination } | null>(null);
  if (picked !== null && picked.shared !== shared) setPicked(null);
  const destination: UploadDestination =
    familyWith.length === 0 ? "personal" : (picked?.value ?? (shared ? "family" : "personal"));
  const list = useDocumentPages(client, { q, shared });
  const unreadOpen = params.get("show") === "unread";
  const [unreadLimit, setUnreadLimit] = useState(UNREAD_STEP);
  const unread = useUnreadFiles(client, unreadLimit);
  const unreadFailed = unread.isError && !unread.data;
  const unreadCount = unreadFailed ? 0 : (unread.data?.files.length ?? 0);
  const setShow = (show: string): void =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (show !== "all") next.set("show", show);
        else next.delete("show");
        return next;
      },
      { replace: true },
    );
  useDocumentsSseInvalidation(tokens);
  // LUM-1009: the tour's "Upload a file" handoff lands here and focuses the heading.
  const headingRef = useRef<HTMLHeadingElement>(null);
  useOnboardingArrivalFocus(headingRef);

  // A new upload can move a row onto the next page; show it once.
  const seen = new Set<number | string>();
  const documents = (list.data?.pages.flatMap((p) => p.documents) ?? []).filter((d) => {
    const key = d.document_id ?? `inflight-${d.in_flight_job_id}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  const filtered = raw.trim() !== "" || q !== "" || shared;
  const nothingYet = !filtered && !unreadOpen && list.isSuccess && documents.length === 0;
  // Files that were not read keep the switch there, also on an empty Library.
  const showSwitch = familyWith.length > 0 || unreadCount > 0 || unreadOpen;

  let body: JSX.Element;
  if (unreadOpen) {
    if (unread.data) {
      body = (
        <UnreadFilesList
          client={client}
          files={unread.data.files}
          loadingMore={unread.isPlaceholderData}
          onMore={
            unread.data.has_more && unreadLimit < UNREAD_MAX
              ? () => setUnreadLimit((n) => Math.min(n * 2, UNREAD_MAX))
              : undefined
          }
        />
      );
    } else if (unreadFailed) {
      body = (
        <ErrorState
          title="Couldn't load this list"
          message="Lumogis couldn't load the files it didn't read. This is usually temporary."
          onRetry={() => void unread.refetch()}
        />
      );
    } else {
      body = (
        <LoadingPlaceholder label="Loading files…">
          <SkeletonText lines={4} />
        </LoadingPlaceholder>
      );
    }
  } else if (list.isPending) {
    body = (
      <LoadingPlaceholder label="Loading documents…">
        <div data-testid="documents-skeleton">
          <SkeletonText lines={6} />
        </div>
      </LoadingPlaceholder>
    );
  } else if (list.isError && !list.data) {
    body = (
      <ErrorState
        title="Couldn't load your library"
        message="Lumogis couldn't load your documents. This is usually temporary."
        onRetry={() => void list.refetch()}
      />
    );
  } else if (nothingYet) {
    body = (
      <EmptyState
        title="No documents yet"
        helperText="Upload a file to build your library, or write a note on the Notes page."
        actions={[{ label: "Open Notes", href: "/capture", primary: true }]}
      />
    );
  } else if (documents.length === 0 && shared && raw.trim() === "" && q === "") {
    body = (
      <p data-testid="documents-family-empty" className="m-0 text-sm text-muted-foreground">
        Nothing in Family yet. Save a file to Family above.
        {user?.role === "admin" ? (
          <>
            {" "}
            <Link to="/settings/family-folder" className="text-accent-text underline underline-offset-2">
              Family folder settings
            </Link>
          </>
        ) : null}
      </p>
    );
  } else if (documents.length === 0) {
    body = (
      <p data-testid="documents-no-match" className="m-0 text-sm text-muted-foreground">
        No documents match.
      </p>
    );
  } else {
    body = (
      <>
        <RowList data-testid="documents-list" aria-label="Your documents">
          {documents.map((doc) => {
            const key = doc.document_id ?? `inflight-${doc.in_flight_job_id}`;
            const label = humanizeStoredName(doc.display_name, doc.file_path);
            const origin = originLabel(doc.file_path);
            const facts = rowFacts(doc);
            return (
              <Row
                key={key}
                dataAttrs={{ "data-document-id": doc.document_id ?? undefined }}
                to={doc.document_id !== null ? `/documents/${doc.document_id}` : undefined}
                icon={ORIGIN_ICONS[originOf(doc.file_path)]}
                title={label}
                truncateTitle
                /* LUM-724: the library now spans three stores. The badge is
                    what keeps one list honest — it answers "where do I go to
                    work with this?", which differs per origin. Uploads get no
                    badge: they are the unremarkable case, and badging every
                    row would make the badge worthless. */
                badge={
                  origin ? (
                    <Badge variant="outline" data-testid="document-origin">
                      {origin}
                    </Badge>
                  ) : undefined
                }
                descriptionTestId="document-row-facts"
                wrapDescription
                description={
                  <>
                    {facts.who}
                    {facts.status ? (
                      <>
                        {" · "}
                        <span className={facts.status.tone === "danger" ? "text-destructive" : undefined}>
                          {facts.status.text}
                        </span>
                      </>
                    ) : null}
                    {facts.date ? ` · ${facts.date}` : null}
                  </>
                }
              />
            );
          })}
        </RowList>
        {list.isFetchNextPageError ? (
          <p role="alert" className="mt-3 mb-0 text-sm">
            Couldn&apos;t load more documents.
          </p>
        ) : null}
        {list.hasNextPage ? (
          <Button
            type="button"
            variant="outline"
            className="mt-3 pointer-coarse:min-h-[44px]"
            disabled={list.isFetchingNextPage}
            onClick={() => void list.fetchNextPage()}
          >
            {list.isFetchingNextPage ? "Loading…" : "Show more"}
          </Button>
        ) : null}
      </>
    );
  }

  return (
    <section data-testid="documents-page">
      <PageHeader {...HEADER_PROPS} headingRef={headingRef} headingTabIndex={-1} />
      <FamilyFolderHint familyWith={familyWith} />
      <DocumentUploadPanel
        client={client}
        familyWith={familyWith}
        destination={destination}
        onDestinationChange={(value) => setPicked({ shared, value })}
      />
      {nothingYet && unreadCount === 0 ? null : (
        <div className="mb-3 flex min-w-0 flex-col items-start gap-2">
          {unreadOpen || nothingYet ? null : (
            <Input
              type="search"
              aria-label="Search documents by name"
              placeholder="Search by name…"
              value={raw}
              onChange={(e) => setRaw(e.target.value)}
              autoComplete="off"
              className="pointer-coarse:min-h-[44px]"
            />
          )}
          {showSwitch ? (
            <>
              <SegmentedControl
                ariaLabel="Which documents to show"
                testId="documents-shared-filter"
                value={unreadOpen ? "unread" : shared ? "shared" : "all"}
                onChange={setShow}
                options={[
                  { value: "all", label: "All" },
                  ...(familyWith.length > 0 ? [{ value: "shared", label: "Family" }] : []),
                  ...(!unreadFailed && (unreadCount > 0 || unreadOpen)
                    ? [
                        {
                          value: "unread",
                          label: unread.data
                            ? `Not read (${unreadCount}${unread.data.has_more ? "+" : ""})`
                            : "Not read",
                        },
                      ]
                    : []),
                ]}
              />
              {shared ? (
                <p className="m-0 text-sm text-muted-foreground">
                  {namesList(["You", ...familyWith])} can see these documents.
                </p>
              ) : null}
            </>
          ) : null}
        </div>
      )}
      {body}
    </section>
  );
}
