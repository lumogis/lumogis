// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What went online, household view (LUM-1038): the admin sees how many questions each member
// sent online and to which models, and nothing finer: no questions, chat names, kinds, times or
// local counts (Core's answer has no field for them). Weeks run in the admin's zone, which the
// header says. This is what the admin sees while browsing; it is not a claim about what an
// admin could download (the page and the user doc say so elsewhere).

import { useQuery } from "@tanstack/react-query";

import { MODELS_QUERY_KEY, type ModelsResponse } from "../../api/models";
import { getHouseholdOnlineActivity } from "../../api/onlineActivity";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { describeError } from "../../copy/errors";
import { modelLabel } from "../chat/answerMeta";
import { householdHeaderLine, memberName } from "../me/onlineActivityWords";
import { OnlineWeekSwitch } from "../me/OnlineWeekSwitch";
import { useOnlineWeekParams } from "../me/useOnlineWeekParams";

export function AdminOnlineActivityView(): JSX.Element {
  const { client } = useAuth();
  const { week, tz, setWeek } = useOnlineWeekParams();
  const q = useQuery({
    queryKey: ["admin", "online-activity", week, tz ?? null],
    queryFn: () => getHouseholdOnlineActivity(client, week, tz),
    staleTime: 5 * 60_000,
    refetchOnMount: week === 0 ? "always" : true,
  });
  const catalog = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => client.getJson<ModelsResponse>("/api/v1/models"),
    staleTime: 60_000,
  });
  const models = catalog.data?.models ?? [];
  const anyCleaned = q.data?.members.some((m) => (m.cleaned_questions ?? 0) > 0) ?? false;

  return (
    <section aria-label="What went online, household" className="flex flex-col gap-4">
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
        <>
          <p data-testid="online-household-header" className="m-0 text-sm text-muted-foreground">
            {householdHeaderLine(q.data)}
          </p>
          <PageSection title="Members">
            <Table scrollLabel="Members">
              <TableHeader>
                <TableRow>
                  <TableHead>Member</TableHead>
                  <TableHead className="text-right">Went online (your weeks)</TableHead>
                  {anyCleaned ? <TableHead className="text-right">Names and numbers hidden</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {q.data.members.map((m) => (
                  <TableRow key={m.user_id} data-testid="online-member-row">
                    <TableCell>{memberName(m.label)}</TableCell>
                    <TableCell className="text-right">{m.online_questions}</TableCell>
                    {anyCleaned ? <TableCell className="text-right">{m.cleaned_questions ?? 0}</TableCell> : null}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </PageSection>
          <PageSection title="Online AI models">
            {q.data.by_model.length === 0 ? (
              <p className="m-0 text-sm text-muted-foreground">No question went to an online AI model.</p>
            ) : (
              <Table scrollLabel="Online AI models">
                <TableHeader>
                  <TableRow>
                    <TableHead>Model</TableHead>
                    <TableHead className="text-right">Questions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {q.data.by_model.map((m) => (
                    <TableRow key={m.model || "unnamed"} data-testid="online-model-row">
                      <TableCell>{m.model === "" ? "An unnamed model" : (modelLabel(m.model, models) ?? m.model)}</TableCell>
                      <TableCell className="text-right">{m.questions}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </PageSection>
        </>
      )}
    </section>
  );
}
