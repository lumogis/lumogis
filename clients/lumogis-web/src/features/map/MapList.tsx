// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Everything on the map as text: entries by kind, each with how many items mention it.
// Choosing one opens the same panel as on the map.

import { useState } from "react";

import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { KIND_LABELS, KIND_ORDER } from "../entities/kindLabels";
import { KindMark } from "./KindMark";
import type { MapModel } from "./mapModel";

export const LIST_PAGE = 200;

export function MapList({ model, onPick }: { model: MapModel; onPick: (id: string) => void }): JSX.Element {
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(LIST_PAGE);
  const wanted = filter.trim().toLocaleLowerCase();
  const matching = model.entries
    .map((entry, index) => ({ entry, count: model.itemsOfEntry[index]!.length }))
    .filter(({ entry }) => !wanted || [entry.name, ...(entry.aliases ?? [])].some((n) => n.toLocaleLowerCase().includes(wanted)));
  const groups = KIND_ORDER.map((kind) => ({ kind, rows: matching.filter((m) => m.entry.kind === kind) })).filter((g) => g.rows.length > 0);
  let left = limit;
  return (
    <div data-testid="map-list" className="flex flex-col gap-3">
      <Input
        type="search"
        aria-label="Filter by name"
        placeholder="Filter by name"
        value={filter}
        className="h-11 text-base lg:max-w-sm"
        onChange={(e) => {
          setFilter(e.target.value);
          setLimit(LIST_PAGE);
        }}
      />
      {groups.length === 0 && <p className="m-0 text-sm text-muted-foreground">Nothing matches this filter.</p>}
      {groups.map(({ kind, rows }) => {
        const shown = rows.slice(0, left);
        left -= shown.length;
        if (shown.length === 0) return null;
        return (
          <section key={kind}>
            <h2 className="m-0 flex items-center gap-2">
              <KindMark kind={kind} />
              {KIND_LABELS[kind]} ({rows.length})
            </h2>
            <ul role="list" className="m-0 grid list-none grid-cols-[repeat(auto-fill,minmax(12rem,1fr))] gap-x-6 p-0">
              {shown.map(({ entry, count }) => (
                <li key={entry.id}>
                  <Button
                    variant="ghost"
                    className="block h-auto w-full rounded-sm px-0 py-1.5 text-left font-normal break-words whitespace-normal"
                    onClick={() => onPick(entry.id)}
                  >
                    <span className="text-accent-text underline underline-offset-2">{entry.name}</span>{" "}
                    <span className="text-muted-foreground">
                      {count} {count === 1 ? "item" : "items"}
                    </span>
                  </Button>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
      {matching.length > limit && (
        <Button variant="outline" className="self-start" onClick={() => setLimit((n) => n + LIST_PAGE)}>
          Show more
        </Button>
      )}
    </div>
  );
}
