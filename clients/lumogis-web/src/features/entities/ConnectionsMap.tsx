// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-196 — the entry and its connections as a picture: the entry in the centre,
// up to twelve connections on one ring, each a real link. Pure SVG with no graph
// library: the list below it holds every connection and is the accessible path,
// so the map only has to be readable and reachable. `radialLayout` is the seam to
// upgrade to a force layout if links between connections are ever drawn.
/* eslint-disable react-refresh/only-export-components */

import { useLinkClickHandler } from "react-router-dom";

import type { EntityConnection, EntityKind } from "../../api/search";
import { connectionWhyLine } from "./connectionText";
import { KIND_LABELS, KIND_ORDER } from "./kindLabels";

export const MAP_MAX = 12;
export const VIEW_WIDTH = 800;
export const VIEW_HEIGHT = 600;
export const RING_RADIUS = 210;
export const POINT_RADIUS = 8;
export const CENTRE_RADIUS = 14;
const LABEL_MAX = 18;
const CENTRE_LABEL_MAX = 24;
const LABEL_GAP = 12;
const CHAR_WIDTH = 6.5;
const LABEL_HEIGHT = 14;

export interface MapSize {
  width: number;
  height: number;
}

export interface MapPoint {
  id: string;
  x: number;
  y: number;
  /** Where the label sits against the point: right of it, left of it, or above/below it. */
  anchor: "start" | "end" | "middle";
}

export interface LabelBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

const round1 = (n: number): number => Math.round(n * 10) / 10;

export function truncateLabel(name: string, max = LABEL_MAX): string {
  return name.length > max ? `${name.slice(0, max)}…` : name;
}

/** The connections the map draws: the `MAP_MAX` with the most shared items (ties: server order). */
export function mapConnections(connections: EntityConnection[]): EntityConnection[] {
  return connections
    .map((c, i) => ({ c, i }))
    .sort((a, b) => b.c.total_shared - a.c.total_shared || a.i - b.i)
    .slice(0, MAP_MAX)
    .sort((a, b) => a.i - b.i)
    .map(({ c }) => c);
}

/** One ring around the centre, ordered by kind then server order so colours sit together. */
export function radialLayout(connections: EntityConnection[], size: MapSize): MapPoint[] {
  const cx = size.width / 2;
  const cy = size.height / 2;
  const kindRank = (k: EntityKind): number => KIND_ORDER.indexOf(k);
  const ordered = connections
    .map((c, i) => ({ c, i }))
    .sort((a, b) => kindRank(a.c.kind) - kindRank(b.c.kind) || a.i - b.i)
    .map(({ c }) => c);
  const n = ordered.length;
  return ordered.map((c, i) => {
    const angle = -Math.PI / 2 + (i * 2 * Math.PI) / n;
    const x = round1(cx + RING_RADIUS * Math.cos(angle));
    const y = round1(cy + RING_RADIUS * Math.sin(angle));
    const anchor = x > cx + 1 ? "start" : x < cx - 1 ? "end" : "middle";
    return { id: c.entity_id, x, y, anchor };
  });
}

interface LabelPlacement {
  box: LabelBox;
  textX: number;
  textY: number;
}

function placeLabel(point: MapPoint, label: string, centreY: number): LabelPlacement {
  const w = CHAR_WIDTH * label.length;
  const h = LABEL_HEIGHT;
  if (point.anchor === "start") {
    return {
      box: { x: point.x + LABEL_GAP, y: point.y - h / 2, w, h },
      textX: point.x + LABEL_GAP,
      textY: point.y + 4,
    };
  }
  if (point.anchor === "end") {
    return {
      box: { x: point.x - LABEL_GAP - w, y: point.y - h / 2, w, h },
      textX: point.x - LABEL_GAP,
      textY: point.y + 4,
    };
  }
  // Straight above or below the centre: the label sits above a top point, below a bottom one.
  const above = point.y < centreY;
  const boxY = above ? point.y - LABEL_GAP - h : point.y + LABEL_GAP;
  return {
    box: { x: point.x - w / 2, y: boxY, w, h },
    textX: point.x,
    textY: boxY + h - 3,
  };
}

/** The rectangle a point's label takes up, for the overlap test. */
export function labelBox(
  point: MapPoint,
  label: string,
  centreY: number = VIEW_HEIGHT / 2,
): LabelBox {
  return placeLabel(point, label, centreY).box;
}

/** The rectangle the entry's own name takes up under the centre circle. */
export function centreLabelBox(label: string): LabelBox {
  const w = CHAR_WIDTH * label.length;
  return {
    x: VIEW_WIDTH / 2 - w / 2,
    y: VIEW_HEIGHT / 2 + CENTRE_RADIUS + 3,
    w,
    h: LABEL_HEIGHT,
  };
}

// Whole class names so Tailwind can see them. Colour never carries meaning alone: the
// legend names each kind and every point is labelled.
const KIND_FILL: Record<EntityKind, string> = {
  person: "fill-[var(--lumogis-accent)]",
  org: "fill-[var(--lumogis-success)]",
  project: "fill-[var(--lumogis-warn)]",
  concept: "fill-[var(--lumogis-fg-muted)]",
  other: "fill-[var(--lumogis-border-strong)]",
};
const KIND_SWATCH: Record<EntityKind, string> = {
  person: "bg-[var(--lumogis-accent)]",
  org: "bg-[var(--lumogis-success)]",
  project: "bg-[var(--lumogis-warn)]",
  concept: "bg-[var(--lumogis-fg-muted)]",
  other: "bg-[var(--lumogis-border-strong)]",
};

function MapLink({
  connection,
  point,
  centreY,
}: {
  connection: EntityConnection;
  point: MapPoint;
  centreY: number;
}): JSX.Element {
  const to = `/entities/${encodeURIComponent(connection.entity_id)}`;
  // Plain click navigates in the app; ctrl/cmd/shift-click and middle-click open a new tab.
  const handleClick = useLinkClickHandler<HTMLAnchorElement>(to);
  const why = connectionWhyLine(connection);
  const label = truncateLabel(connection.name);
  const { textX, textY } = placeLabel(point, label, centreY);
  return (
    <a
      href={to}
      onClick={handleClick}
      aria-label={`${connection.name}: ${why}`}
      className="cursor-pointer [&:focus-visible>circle]:stroke-[var(--lumogis-accent-ink)] [&:focus-visible>circle]:stroke-[3] focus-visible:outline-none"
    >
      <title>{connection.name}</title>
      <circle
        cx={point.x}
        cy={point.y}
        r={POINT_RADIUS}
        className={KIND_FILL[connection.kind]}
      />
      <text
        x={textX}
        y={textY}
        textAnchor={point.anchor}
        fontSize={12}
        paintOrder="stroke"
        strokeWidth={4}
        className="fill-[var(--lumogis-fg)] stroke-[var(--lumogis-bg)]"
      >
        {label}
      </text>
    </a>
  );
}

export interface ConnectionsMapProps {
  entryName: string;
  connections: EntityConnection[];
}

export function ConnectionsMap({ entryName, connections }: ConnectionsMapProps): JSX.Element {
  const drawn = mapConnections(connections);
  const size = { width: VIEW_WIDTH, height: VIEW_HEIGHT };
  const points = radialLayout(drawn, size);
  const byId = new Map(drawn.map((c) => [c.entity_id, c]));
  const cx = VIEW_WIDTH / 2;
  const cy = VIEW_HEIGHT / 2;
  const centreLabel = truncateLabel(entryName, CENTRE_LABEL_MAX);
  const kindsPresent = KIND_ORDER.filter((k) => drawn.some((c) => c.kind === k));
  const capped = connections.length > MAP_MAX;
  const capLine = `The map shows the ${MAP_MAX} strongest connections; all ${connections.length} are listed below.`;

  return (
    <figure
      data-testid="connections-map"
      role="group"
      aria-label={`Map of ${entryName} and ${drawn.length} ${
        drawn.length === 1 ? "connection" : "connections"
      }. The same entries are listed below.`}
      className="m-0"
    >
      <svg
        viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
        className="h-auto w-full"
        aria-hidden={false}
      >
        {points.map((p) => {
          const c = byId.get(p.id)!;
          return (
            <line
              key={`spoke-${p.id}`}
              x1={cx}
              y1={cy}
              x2={p.x}
              y2={p.y}
              className="stroke-[var(--lumogis-border-strong)]"
              strokeWidth={1 + Math.min(3, Math.log2(Math.max(1, c.total_shared)))}
            >
              <title>{connectionWhyLine(c)}</title>
            </line>
          );
        })}
        {points.map((p) => (
          <MapLink key={p.id} connection={byId.get(p.id)!} point={p} centreY={cy} />
        ))}
        <circle cx={cx} cy={cy} r={CENTRE_RADIUS} className="fill-[var(--lumogis-fg)]" />
        <text
          x={cx}
          y={cy + CENTRE_RADIUS + 14}
          textAnchor="middle"
          fontSize={13}
          fontWeight={600}
          paintOrder="stroke"
          strokeWidth={4}
          className="fill-[var(--lumogis-fg)] stroke-[var(--lumogis-bg)]"
        >
          {centreLabel}
        </text>
      </svg>
      <figcaption className="sr-only">
        {capped ? capLine : `Map of ${entryName} and its connections.`}
      </figcaption>
      {capped && <p className="m-0 mt-1 text-xs text-muted-foreground">{capLine}</p>}
      <ul role="list" className="m-0 mt-2 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-xs">
        {kindsPresent.map((k) => (
          <li key={k} className="flex items-center gap-1.5">
            <span aria-hidden className={`inline-block size-2.5 rounded-full ${KIND_SWATCH[k]}`} />
            {KIND_LABELS[k]}
          </li>
        ))}
      </ul>
    </figure>
  );
}
