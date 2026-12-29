// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Apps (admin, LUM-1061, LUM-1045 D4): every optional part of Lumogis
// with an honest status. The only switches are the knowledge graph's, web search's and the text cleaner's,
// and each lives on its own page: this page links there rather than keeping a second switch. Real
// off switches for the other parts are LUM-462's.

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { ADMIN_APPS_QUERY_KEY, fetchAdminApps, type AdminAppPart, type AppPartId } from "../../api/adminApps";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Badge } from "../../components/ui/badge";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../../components/ui/collapsible";
import { docUrl } from "../../copy/docLinks";
import { describeError } from "../../copy/errors";
import { statusWords } from "./appStatusWords";

const VOICE_DOCS = docUrl("docs/deployment/quickstart.md", "speech-to-text");

const PARTS: Record<AppPartId, { name: string; line: string; href?: string }> = {
  email: { name: "Email", line: "Lumogis reads the mailboxes members connect.", href: "/settings/email" },
  feeds: { name: "Feeds and web pages", line: "News feeds and web pages Lumogis keeps an eye on.", href: "/settings/feeds" },
  paperless: { name: "Paperless", line: "Documents from a Paperless-ngx archive.", href: "/settings/paperless" },
  knowledge_graph: {
    name: "Knowledge graph",
    line: "Links people, places and things across your documents.",
    href: "/settings/knowledge-graph",
  },
  voice: { name: "Voice", line: "Speak instead of typing, in chat and in email." },
  web_search: { name: "Web search", line: "Look things up on the web from chat", href: "/settings/web-search" },
  home_assistant: {
    name: "Home Assistant",
    line: "Lumogis reads your home's state, logbook and cameras to answer questions about the house.",
    href: "/settings/home-assistant",
  },
  text_cleaner: {
    name: "Text cleaner",
    line: "Hides names and numbers in a question before it goes online, at the level Online AI, cleaned.",
    href: "/settings/text-cleaner",
  },
};

/** Parts with a Turn on and a Turn off on their own page. */
const SWITCHED: ReadonlySet<AppPartId> = new Set(["knowledge_graph", "web_search", "text_cleaner"]);

function actionLabel(part: AdminAppPart): string {
  if (SWITCHED.has(part.id)) return part.status === "not_set_up" ? "Turn on" : "Manage";
  if (part.id === "home_assistant") return part.status === "not_set_up" ? "Set up" : "Manage";
  return part.status === "set_up" ? "Open" : "Set up";
}

function PartRow({ part }: { part: AdminAppPart }): JSX.Element {
  const meta = PARTS[part.id];
  const good = part.status === "on" || part.status === "set_up";
  return (
    <li className="flex flex-col gap-1 py-3" data-testid={`app-part-${part.id}`}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="flex min-w-0 flex-1 basis-48 flex-col">
          <span className="text-sm font-medium">{meta.name}</span>
          <span className="text-xs text-muted-foreground">{meta.line}</span>
        </span>
        <Badge variant={good ? "default" : part.status === "needs_attention" ? "destructive" : "outline"}>
          {statusWords(part)}
        </Badge>
        {meta.href ? (
          <Link
            to={meta.href}
            aria-label={`${actionLabel(part)}: ${meta.name}`}
            data-testid="settings-apps-action"
            className="inline-flex min-h-9 items-center justify-center text-sm text-accent-text underline underline-offset-2 pointer-coarse:min-h-[44px] pointer-coarse:min-w-[44px]"
          >
            {actionLabel(part)}
          </Link>
        ) : null}
      </div>
      {part.id === "voice" && part.status === "not_installed" ? (
        <Collapsible>
          <CollapsibleTrigger
            data-testid="settings-apps-howto"
            className="inline-flex min-h-9 items-center text-sm text-accent-text underline underline-offset-2 pointer-coarse:min-h-[44px]"
          >
            How to add it
          </CollapsibleTrigger>
          <CollapsibleContent className="pt-2 text-sm text-muted-foreground">
            {/* The guide link sits inside a sentence, so it keeps its text size (WCAG 2.5.8 inline exception). */}
            <p className="m-0">
              Voice runs a small speech engine on this computer; your audio never leaves it, unless you let Talk use Home Assistant's speech recognition. Whoever runs the
              server switches it on in the install's settings file and restarts Lumogis. The steps are in the{" "}
              <a href={VOICE_DOCS} target="_blank" rel="noopener noreferrer" className="text-accent-text underline">
                speech-to-text guide
              </a>
              .
            </p>
          </CollapsibleContent>
        </Collapsible>
      ) : null}
    </li>
  );
}

export function AdminAppsView(): JSX.Element {
  const { client } = useAuth();
  const q = useQuery({ queryKey: ADMIN_APPS_QUERY_KEY, queryFn: () => fetchAdminApps(client) });
  if (q.isPending) {
    return (
      <LoadingPlaceholder label="Loading…">
        <SkeletonText lines={5} />
      </LoadingPlaceholder>
    );
  }
  if (q.isError) {
    return (
      <ErrorState
        message={describeError(q.error, { action: "load the apps" }).message}
        onRetry={() => void q.refetch()}
      />
    );
  }
  return (
    <PageSection title="Parts of Lumogis" description="Each part works only once it is set up. Members set up their own email, feeds and Paperless.">
      <ul role="list" aria-label="Parts of Lumogis" className="m-0 flex list-none flex-col divide-y divide-border p-0">
        {q.data.parts.map((p) => (
          <PartRow key={p.id} part={p} />
        ))}
      </ul>
    </PageSection>
  );
}
