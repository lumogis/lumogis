// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Where the entries stand, on this visit. No entry has a place yet: the whole map is
// arranged. Otherwise only the new entries are fitted in, at once, and nothing else moves.
// New places are saved; a save that fails is silent, the picture stays and the next visit
// tries again.

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import type { ApiClient } from "../../api/client";
import { MAP_QUERY_KEY, saveMapPlaces, type KnowledgeMapResponse, type MapPlace } from "../../api/knowledgeMap";
import { arrangeAll, placeNew, type Pause, type Point } from "./mapLayout";
import type { MapModel } from "./mapModel";

const SLICE_MS = 12;

/** Lets the browser draw every few milliseconds, and stops once nobody waits any more. */
function makePause(wanted: () => boolean): Pause {
  let since = performance.now();
  return () => {
    if (!wanted()) return false;
    if (performance.now() - since < SLICE_MS) return true;
    return new Promise<boolean>((resolve) =>
      setTimeout(() => {
        since = performance.now();
        resolve(wanted());
      }, 0),
    );
  };
}

export interface MapPlaces {
  /** One place for each entry of the model, or null during the very first arrangement. */
  places: Point[] | null;
  /** Goes up when entries that were on screen may have moved. */
  arrangement: number;
  /** More than half of the entries were new on this visit. */
  grownALot: boolean;
  dismissGrown: () => void;
  arrangeAgain: () => void;
}

export function useMapPlaces(model: MapModel | null, client: ApiClient): MapPlaces {
  const queryClient = useQueryClient();
  /** The place each entry has on screen. It wins over the saved one. */
  const onScreen = useRef(new Map<string, Point>());
  /** Tells that a whole arrangement has replaced what is on screen. */
  const [laid, setLaid] = useState({ version: 0, arrangement: 0 });
  /** Entries whose place was sent on this visit: not sent again if that failed. */
  const sent = useRef(new Set<string>());
  const [grownALot, setGrownALot] = useState(false);
  const mounted = useRef(true);
  /** Counts "Arrange again", so that only the latest one is applied. */
  const again = useRef(0);

  const places = useMemo((): Point[] | null => {
    if (!model) return null;
    const known = model.entries.map(
      (e) => onScreen.current.get(e.id) ?? (e.x != null && e.y != null ? { x: e.x, y: e.y } : null),
    );
    if (known.every((p): p is Point => p !== null)) return known;
    return known.some((p) => p !== null) ? placeNew(model, known) : null;
    // `laid` changes what `onScreen` holds.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, laid]);

  useLayoutEffect(() => {
    if (places) model!.entries.forEach((e, i) => onScreen.current.set(e.id, places[i]!));
  }, [model, places]);

  const lay = useCallback((of: MapModel, points: Point[], moved: boolean) => {
    onScreen.current = new Map(of.entries.map((e, i) => [e.id, points[i]!]));
    setLaid((l) => ({ version: l.version + 1, arrangement: l.arrangement + (moved ? 1 : 0) }));
  }, []);

  const save = useCallback(
    async (of: MapModel, points: Point[], which: number[], replace: boolean) => {
      const list: MapPlace[] = which.map((i) => ({ id: of.entries[i]!.id, ...points[i]! }));
      for (const p of list) sent.current.add(p.id);
      try {
        await saveMapPlaces(client, list, replace);
      } catch {
        return;
      }
      // Into the cached answer, so that it agrees with the server.
      const saved = new Map(list.map((p) => [p.id, p]));
      queryClient.setQueryData<KnowledgeMapResponse>(MAP_QUERY_KEY, (old) =>
        old && {
          ...old,
          entries: old.entries.map((e) => {
            const place = saved.get(e.id);
            return place ? { ...e, x: place.x, y: place.y } : e;
          }),
        },
      );
    },
    [client, queryClient],
  );

  useEffect(() => {
    if (!model) return;
    let cancelled = false;
    const run = async (): Promise<void> => {
      // React runs effects twice in development: the first run stops here, so nothing is saved twice.
      await Promise.resolve();
      if (cancelled) return;
      const points = places ?? (await arrangeAll(model, makePause(() => !cancelled)));
      if (!points || cancelled) return;
      const unsaved = model.entries.flatMap((e, i) =>
        (e.x == null || e.y == null) && !sent.current.has(e.id) ? [i] : [],
      );
      if (unsaved.length > 0) {
        if (unsaved.length < model.entries.length && unsaved.length > model.entries.length / 2) setGrownALot(true);
        void save(model, points, unsaved, false);
      }
      if (!places) lay(model, points, false);
    };
    void run();
    return () => {
      cancelled = true;
    };
  }, [model, places, save, lay]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const arrangeAgain = useCallback(() => {
    if (!model) return;
    setGrownALot(false);
    const run = ++again.current;
    void (async () => {
      const points = await arrangeAll(model, makePause(() => mounted.current && again.current === run));
      if (!points) return;
      void save(model, points, points.map((_, i) => i), true);
      lay(model, points, true);
    })();
  }, [model, save, lay]);

  return {
    places,
    arrangement: laid.arrangement,
    grownALot,
    dismissGrown: () => setGrownALot(false),
    arrangeAgain,
  };
}
