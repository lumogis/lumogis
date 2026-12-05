// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "How answers were rated" (LUM-1047): thumbs per model, added up across every member and
// every version of an answer. Counts only: Core sends model ids, and this card resolves the
// friendly names itself (`modelLabel`, the same helper the chat uses). LUM-1045 moves this
// card to the AI models page as it is.

import { useQuery } from "@tanstack/react-query";

import { getAnswerRatings } from "../../api/adminAnswerRatings";
import type { ApiClient } from "../../api/client";
import type { ModelsResponse } from "../../api/models";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { describeError } from "../../copy/errors";
import { modelLabel } from "../chat/answerMeta";

export function AnswerRatingsCard({ client }: { client: ApiClient }): JSX.Element {
  const ratings = useQuery({
    queryKey: ["admin", "answer-ratings"],
    queryFn: () => getAnswerRatings(client),
  });
  // Names are a nicety: a catalog that fails to load leaves the raw ids.
  const catalog = useQuery({
    queryKey: ["models"],
    queryFn: () => client.getJson<ModelsResponse>("/api/v1/models"),
    staleTime: 60_000,
  });
  const models = catalog.data?.models ?? [];

  return (
    <section aria-label="How answers were rated">
      <PageSection
        title="How answers were rated"
        description="Thumbs up and down per model, added up across every member, including answers that were later regenerated. In a small household, a model only one person uses shows that person's ratings."
      >
        {ratings.isPending ? (
          <LoadingPlaceholder>
            <SkeletonText />
          </LoadingPlaceholder>
        ) : ratings.isError ? (
          <ErrorAlert error={describeError(ratings.error, { action: "load the ratings" })} />
        ) : ratings.data.models.length === 0 ? (
          <p className="m-0 text-sm text-muted-foreground">No answers have been rated yet.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Model</TableHead>
                <TableHead className="text-right">Good</TableHead>
                <TableHead className="text-right">Bad</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {ratings.data.models.map((m) => (
                <TableRow key={m.model ?? "unknown"}>
                  <TableCell>{m.model === null ? "Unknown model" : (modelLabel(m.model, models) ?? m.model)}</TableCell>
                  <TableCell className="text-right">{m.up}</TableCell>
                  <TableCell className="text-right">{m.down}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </PageSection>
    </section>
  );
}
