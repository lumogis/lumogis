// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Connections" on the entry page (LUM-196): the other entries that appear in the same
// documents, chats or notes as this one, why, and up to three of the items they share
// (GET /api/v1/kg/entities/{id}/connections). The server counts only items the viewer can
// open. On a wide screen "Show as map" draws the same rows as a picture; the list always
// renders and is the accessible path.
/* eslint-disable react-refresh/only-export-components */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { ApiError, type ApiClient } from "../../api/client";
import { useShellState } from "../../api/meShell";
import {
  getEntityConnections,
  type EntityConnection,
  type EntityConnectionExample,
} from "../../api/search";
import { GraphOffHint } from "../../components/GraphOffHint";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { connectionWhyLine } from "./connectionText";
import { ConnectionsMap } from "./ConnectionsMap";
import { KIND_LABELS, KIND_ORDER } from "./kindLabels";

export { connectionWhyLine };

/**
 * The map is drawn from the same Postgres rows as the list, so it could show in every graph
 * mode. Agreed scope (option 3B): only with the knowledge graph on. Set to `false` to show
 * it always, and delete `GraphOffHint`, which then has no caller.
 */
export const MAP_NEEDS_GRAPH = true;

const CONNECTIONS_LIMIT = 25;
const LINK_CLASS = "text-accent-text underline underline-offset-2";

function exampleHref(e: EntityConnectionExample): string {
  const id = encodeURIComponent(e.ref_id);
  if (e.kind === "document") return `/documents/${id}`;
  if (e.kind === "note") return `/capture/${id}`;
  return `/chat/${id}`;
}

export interface EntityConnectionsProps {
  entityId: string;
  client: ApiClient;
  /** False for another member's shared entry (adds the "only shared items" note). */
  isOwner?: boolean;
  entryName: string;
}

function ConnectionRow({ c }: { c: EntityConnection }): JSX.Element {
  return (
    <li data-testid="connection-row" className="py-1.5 text-sm break-words">
      <Link to={`/entities/${encodeURIComponent(c.entity_id)}`} className={LINK_CLASS}>
        {c.name}
      </Link>
      <div className="text-xs text-muted-foreground">{connectionWhyLine(c)}</div>
      {c.examples.length > 0 && (
        <div className="text-xs">
          {c.examples.map((e, i) => (
            <span key={`${e.kind}:${e.ref_id}`}>
              {i > 0 && <span className="text-muted-foreground"> · </span>}
              <Link to={exampleHref(e)} className={LINK_CLASS}>
                {e.title}
              </Link>
            </span>
          ))}
        </div>
      )}
    </li>
  );
}

export function EntityConnections({
  entityId,
  client,
  isOwner = true,
  entryName,
}: EntityConnectionsProps): JSX.Element | null {
  const shell = useShellState();
  const [showMap, setShowMap] = useState(false);
  const q = useQuery({
    queryKey: ["kg", "entities", "connections", entityId],
    queryFn: ({ signal }) => getEntityConnections(client, entityId, CONNECTIONS_LIMIT, signal),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });

  if (q.isError) {
    // The entry is gone or not visible: its card says so, and trying again would not help.
    if (q.error instanceof ApiError && q.error.status === 404) return null;
    return (
      <div data-testid="entity-connections">
        <PageSection title="Connections">
          <ErrorState
            title="Couldn't load connections."
            message="Please try again in a moment."
            onRetry={() => void q.refetch()}
            doctorHint={false}
          />
        </PageSection>
      </div>
    );
  }

  if (q.isPending) {
    return (
      <div data-testid="entity-connections">
        <PageSection title="Connections">
          <LoadingPlaceholder label="Loading…">
            <SkeletonText lines={3} />
          </LoadingPlaceholder>
        </PageSection>
      </div>
    );
  }

  const { connections, total, truncated } = q.data;
  const graphOn = shell?.knowledge_graph_on === true;
  const graphOff = shell?.knowledge_graph_on === false;
  const mapAllowed = MAP_NEEDS_GRAPH ? graphOn : true;
  const hintShown = MAP_NEEDS_GRAPH && graphOff;
  const groups = KIND_ORDER.map((k) => ({
    kind: k,
    rows: connections.filter((c) => c.kind === k),
  })).filter((g) => g.rows.length > 0);

  return (
    <div data-testid="entity-connections">
      <PageSection title="Connections">
        <p className="m-0 text-sm text-muted-foreground">
          Entries that appear in the same documents, chats or notes as this one.
        </p>
        {!isOwner && (
          <p className="m-0 mt-1 text-xs text-muted-foreground">
            Only items shared with the household count.
          </p>
        )}
        {connections.length === 0 && (
          <p className="m-0 mt-3 text-sm text-muted-foreground">No connections yet.</p>
        )}
        {connections.length > 0 && mapAllowed && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="mt-3 hidden sm:inline-flex"
            aria-pressed={showMap}
            onClick={() => setShowMap((v) => !v)}
          >
            {showMap ? "Hide map" : "Show as map"}
          </Button>
        )}
        {connections.length > 0 && hintShown && (
          <div className="mt-3 hidden sm:block">
            <GraphOffHint />
          </div>
        )}
        {showMap && mapAllowed && connections.length > 0 && (
          <div className="mt-3 hidden sm:block">
            <ConnectionsMap entryName={entryName} connections={connections} />
          </div>
        )}
        {groups.map((g) => (
          <div key={g.kind} className="mt-3">
            <h4 className="m-0 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              {KIND_LABELS[g.kind]}
            </h4>
            <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0">
              {g.rows.map((c) => (
                <ConnectionRow key={c.entity_id} c={c} />
              ))}
            </ul>
          </div>
        ))}
        {truncated && (
          <p className="m-0 mt-3 text-xs text-muted-foreground">
            Showing the {connections.length} strongest of {total} connections.
          </p>
        )}
      </PageSection>
    </div>
  );
}
