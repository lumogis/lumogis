// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Privacy and data → What went online (LUM-1038), the member's own page: how many of
// their chat questions went to an online AI model this week or last week, to which models, what
// was sent with them, and which chats they were in. Every sentence comes from
// `onlineActivityWords.ts`; the numbers and week bounds are computed by Core.
//
// NOTE (follow-up): the browser zone only buckets this page. The Monday notification needs a
// SAVED zone, so an offer here ("Use this time zone for notifications?") would close the UTC
// gap; it is not built yet. The zone line below says what is used and links to the setting.

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { MODELS_QUERY_KEY, type ModelsResponse } from "../../api/models";
import { getMyOnlineActivity, type OnlineActivityResponse } from "../../api/onlineActivity";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { describeError } from "../../copy/errors";
import { modelLabel } from "../chat/answerMeta";
import { RouteIcon } from "../chat/RouteIcon";
import {
  adminSeesLine,
  backgroundLines,
  checksFailedLine,
  cleanedLine,
  connectedAppLine,
  headline,
  localLine,
  lookupLine,
  NOTE_PAGES_NOT_COUNTED,
  otherLine,
  recordedSinceLine,
  sentWithLine,
  shortDate,
  zoneLine,
  zoneNote,
} from "./onlineActivityWords";
import { OnlineWeekSwitch } from "./OnlineWeekSwitch";
import { useOnlineWeekParams } from "./useOnlineWeekParams";

function Lines({ items }: { items: Array<{ key: string; node: ReactNode } | null> }): JSX.Element | null {
  const shown = items.filter((s): s is { key: string; node: ReactNode } => s !== null);
  if (shown.length === 0) return null;
  return (
    <ul className="m-0 flex list-none flex-col gap-2 p-0 text-sm text-muted-foreground">
      {shown.map((s) => (
        <li key={s.key}>{s.node}</li>
      ))}
    </ul>
  );
}

const text = (s: string | null): { key: string; node: ReactNode } | null =>
  s === null || s === "" ? null : { key: s, node: s };

export function MeOnlineActivityView(): JSX.Element {
  const { client } = useAuth();
  const { week, tz, setWeek } = useOnlineWeekParams();

  const q = useQuery({
    queryKey: ["me", "online-activity", week, tz ?? null],
    queryFn: () => getMyOnlineActivity(client, week, tz),
    staleTime: 5 * 60_000,
    // This week so far changes with every question: opening the page reads it fresh.
    refetchOnMount: week === 0 ? "always" : true,
  });
  // Names are a nicety: a catalog that fails to load leaves the raw ids.
  const catalog = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => client.getJson<ModelsResponse>("/api/v1/models"),
    staleTime: 60_000,
  });
  const models = catalog.data?.models ?? [];

  return (
    <section aria-label="What went online" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <OnlineWeekSwitch week={week} onChange={setWeek} />
      </div>
      {q.isPending ? (
        <LoadingPlaceholder>
          <SkeletonText />
        </LoadingPlaceholder>
      ) : q.isError ? (
        <ErrorAlert error={describeError(q.error, { action: "load what went online" })} />
      ) : (
        <Loaded resp={q.data} models={models} />
      )}
    </section>
  );
}

function Loaded({
  resp,
  models,
}: {
  resp: OnlineActivityResponse;
  models: ModelsResponse["models"];
}): JSX.Element {
  const since = recordedSinceLine(resp);
  const note = zoneNote(resp);
  const connected = connectedAppLine(resp);
  return (
    <>
      <PageSection title={resp.week === 1 ? "Last week" : "This week so far"}>
        <div className="flex flex-col gap-3">
          {since !== null ? (
            <p data-testid="online-recorded-since" className="m-0 text-sm text-muted-foreground">
              {since}
            </p>
          ) : null}
          <p data-testid="online-headline" className="m-0 text-base font-medium">
            {headline(resp, models)}
          </p>
          <Lines
            items={[
              text(cleanedLine(resp)),
              text(localLine(resp)),
              text(sentWithLine(resp)),
              text(lookupLine(resp, models)),
              text(NOTE_PAGES_NOT_COUNTED),
              text(otherLine(resp)),
              connected === null
                ? null
                : {
                    key: connected,
                    node: (
                      <>
                        {connected}{" "}
                        <Link className="underline underline-offset-2" to="/settings/connected-apps">
                          Connected AI apps
                        </Link>
                      </>
                    ),
                  },
              ...backgroundLines(resp, models).map(text),
              text(checksFailedLine(resp)),
            ]}
          />
          <p className="m-0 text-sm text-muted-foreground">{adminSeesLine()}</p>
        </div>
      </PageSection>

      {resp.chats.length > 0 ? (
        <PageSection title="Chats with online answers">
          <Table scrollLabel="Chats with online answers">
            <TableHeader>
              <TableRow>
                <TableHead>Chat</TableHead>
                <TableHead className="text-right">Answers</TableHead>
                <TableHead>Models</TableHead>
                <TableHead>Last</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {resp.chats.map((c) => (
                <TableRow key={c.conversation_id} data-testid="online-chat-row">
                  <TableCell>
                    <span className="inline-flex items-center gap-1.5">
                      <RouteIcon route={{ path: "cloud", kept_local_sent: c.kept_local_sent }} />
                      <Link className="underline underline-offset-2" to={`/chat/${c.conversation_id}`}>
                        {c.title}
                      </Link>
                    </span>
                  </TableCell>
                  <TableCell className="text-right">{c.answers}</TableCell>
                  <TableCell>{c.models.map((m) => modelLabel(m, models) ?? m).join(", ")}</TableCell>
                  <TableCell>{shortDate(c.last_at, resp.timezone)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {resp.more_chats > 0 ? (
            <p className="m-0 mt-2 text-sm text-muted-foreground">
              and {resp.more_chats} more {resp.more_chats === 1 ? "chat" : "chats"}
            </p>
          ) : null}
        </PageSection>
      ) : null}

      <p data-testid="online-zone" className="m-0 text-xs text-muted-foreground">
        {zoneLine(resp)}
        {note !== null ? (
          <>
            {" "}
            {note}{" "}
            <Link className="underline underline-offset-2" to="/settings/notifications">
              Set your time zone
            </Link>
          </>
        ) : null}
      </p>
    </>
  );
}
