// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The map of memories (/map): everything the member may see as one picture, with a search,
// a panel that says why things are linked, and a list of the same entries as text. What is
// chosen is in the address, so Back walks back. Nothing is kept in browser storage.

import { useQuery } from "@tanstack/react-query";
import { Ellipsis, Maximize2, Minus, Plus, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { getKnowledgeMap, MAP_QUERY_KEY } from "../../api/knowledgeMap";
import type { EntityKind } from "../../api/search";
import { useAuth } from "../../auth/AuthProvider";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { EmptyState } from "../../components/page/EmptyState";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageHeader } from "../../components/page/PageHeader";
import { Button } from "../../components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "../../components/ui/dropdown-menu";
import { help } from "../../copy/help";
import { pageDocs } from "../../copy/helpDocs";
import { KIND_LABELS, KIND_ORDER } from "../entities/kindLabels";
import { KindMark } from "./KindMark";
import { MapCanvas, type MapCanvasHandle } from "./MapCanvas";
import { buildGeometry, type Box, type Target } from "./mapDraw";
import { itemHomes } from "./mapLayout";
import { MapList } from "./MapList";
import {
  buildModel,
  choiceFromParams,
  highlightFor,
  itemKey,
  missingFrom,
  missingText,
  paramsForChoice,
  type MapChoice,
  type MapModel,
} from "./mapModel";
import { MapPanel } from "./MapPanel";
import { MapSearch } from "./MapSearch";
import { useMapPlaces } from "./useMapPlaces";

const TRAIL_LENGTH = 8;

/** How much of a phone screen the sheet with the panel takes. */
type Sheet = "low" | "half" | "tall";
const SHEET_HEIGHT: Record<Sheet, string> = { low: "[--sheet:3.25rem]", half: "[--sheet:40%]", tall: "[--sheet:88%]" };
const NEXT_SHEET: Record<Sheet, Sheet> = { half: "tall", tall: "low", low: "half" };

/** The name of what is chosen, or null for nothing and for things not on the map. */
function choiceName(model: MapModel, choice: MapChoice): string | null {
  const entry = (id: string): string | undefined => model.entries[model.entryById.get(id) ?? -1]?.name;
  if (choice.type === "entry") return entry(choice.id) ?? null;
  if (choice.type === "item") return model.items[model.itemByKey.get(choice.key) ?? -1]?.title ?? null;
  if (choice.type === "way") {
    const from = entry(choice.from);
    const to = entry(choice.to);
    return from && to ? `${from} to ${to}` : null;
  }
  return null;
}

/** The kinds that must be switched on for a choice to be seen on the map. */
function kindsNeeded(model: MapModel, choice: MapChoice): EntityKind[] {
  let entries: Array<number | undefined> = [];
  if (choice.type === "entry") entries = [model.entryById.get(choice.id)];
  if (choice.type === "way") {
    // The whole chain, with the home of each item on it: an item is hidden with its home's kind.
    const way = highlightFor(model, choice);
    const homes = itemHomes(model);
    if (way) entries = [...way.entries, ...[...way.items].map((i) => homes[i])];
  }
  if (choice.type === "item") {
    const item = model.itemByKey.get(choice.key);
    if (item !== undefined) entries = [itemHomes(model)[item]];
  }
  return entries.flatMap((e) => model.entries[e ?? -1]?.kind ?? []);
}

/** One entry or item for "Surprise me": an item that links something, else any entry. */
function surprise(model: MapModel, not: string): MapChoice {
  const linking = model.items.filter((i) => i.entries.length > 1 && itemKey(i) !== not);
  const pick = <T,>(list: T[]): T => list[Math.floor(Math.random() * list.length)]!;
  if (linking.length > 0) return { type: "item", key: itemKey(pick(linking)) };
  return { type: "entry", id: pick(model.entries).id };
}

export function MapPage(): JSX.Element {
  const { client } = useAuth();
  const [params, setParams] = useSearchParams();
  const q = useQuery({
    queryKey: MAP_QUERY_KEY,
    queryFn: ({ signal }) => getKnowledgeMap(client, signal),
    // Documents, notes and chats change without telling the map: ask again on every visit.
    staleTime: 60_000,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    // Places on screen win over saved ones, so an old answer shown on a return would hide
    // an "Arrange again" made on another device.
    gcTime: 0,
  });
  const model = useMemo(() => (q.data ? buildModel(q.data) : null), [q.data]);
  const { places, arrangement, grownALot, dismissGrown, arrangeAgain } = useMapPlaces(model, client);
  const { confirm, dialog } = useConfirm();

  const address = params.toString();
  const choice = useMemo(() => choiceFromParams(new URLSearchParams(address)), [address]);
  const [listOpen, setListOpen] = useState(false);
  const [canDraw, setCanDraw] = useState(true);
  const [hiddenKinds, setHiddenKinds] = useState<ReadonlySet<EntityKind>>(new Set());
  const [sheet, setSheet] = useState<Sheet>("half");
  // A new choice raises a low panel and switches its kinds back on. Done while rendering, not
  // in an effect, so that the canvas has both when it works out where to fly.
  const [sheetAddress, setSheetAddress] = useState(address);
  if (sheetAddress !== address) {
    setSheetAddress(address);
    if (choice.type !== "none") setSheet((s) => (s === "low" ? "half" : s));
    const needed = model ? kindsNeeded(model, choice) : [];
    if (needed.some((k) => hiddenKinds.has(k))) setHiddenKinds(new Set([...hiddenKinds].filter((k) => !needed.includes(k))));
  }
  const [trail, setTrail] = useState<Array<{ address: string; choice: MapChoice }>>([]);
  const canvasRef = useRef<MapCanvasHandle>(null);
  const panelRef = useRef<HTMLElement>(null);
  const mapRef = useRef<HTMLDivElement>(null);

  const geometry = useMemo(() => (model && places ? buildGeometry(model, places) : null), [model, places]);
  const light = useMemo(() => (model ? highlightFor(model, choice) : null), [model, choice]);
  const chosen = useMemo((): Target | null => {
    if (!model) return null;
    const entry = choice.type === "entry" ? model.entryById.get(choice.id) : undefined;
    if (entry !== undefined) return { entry };
    const item = choice.type === "item" ? model.itemByKey.get(choice.key) : undefined;
    return item === undefined ? null : { item };
  }, [model, choice]);

  const choose = useCallback(
    (next: MapChoice) => {
      const target = new URLSearchParams(paramsForChoice(next));
      if (target.toString() !== address) setParams(target);
    },
    [address, setParams],
  );
  const chooseTarget = useCallback(
    (target: Target | null) => {
      if (!model || !target) return choose({ type: "none" });
      if ("entry" in target) choose({ type: "entry", id: model.entries[target.entry]!.id });
      else choose({ type: "item", key: itemKey(model.items[target.item]!) });
    },
    [model, choose],
  );

  /** Set by a choice made in the panel: what was activated goes, so focus moves to the new heading. */
  const fromPanel = useRef(false);
  const chooseInPanel = useCallback(
    (next: MapChoice) => {
      fromPanel.current = new URLSearchParams(paramsForChoice(next)).toString() !== address;
      choose(next);
    },
    [address, choose],
  );
  const handled = useRef<string | null>(null);

  // A new choice: its panel from the top, and the trail.
  // Only a new address counts, not a new answer from the server.
  useEffect(() => {
    if (!model || handled.current === address) return;
    handled.current = address;
    if (panelRef.current) panelRef.current.scrollTop = 0;
    if (fromPanel.current) {
      fromPanel.current = false;
      panelRef.current?.querySelector<HTMLElement>("[data-panel-heading]")?.focus({ preventScroll: true });
    }
    if (choice.type === "none") return setTrail([]);
    setTrail((last) => {
      const at = last.findIndex((t) => t.address === address);
      return at >= 0 ? last.slice(0, at + 1) : [...last, { address, choice }].slice(-TRAIL_LENGTH);
    });
  }, [address, choice, model]);

  const coveredBelow = useCallback((): number => {
    const panel = panelRef.current;
    return panel && getComputedStyle(panel).position === "absolute" ? panel.offsetHeight : 0;
  }, []);
  const controls = useCallback((): Box[] => {
    const map = mapRef.current;
    if (!map) return [];
    const origin = map.getBoundingClientRect();
    return Array.from(map.querySelectorAll("[data-map-controls] button"), (button): Box => {
      const r = button.getBoundingClientRect();
      return [r.left - origin.left, r.top - origin.top, r.width, r.height];
    }).filter(([, , width]) => width > 0);
  }, []);
  const openPanel = useCallback(() => {
    setSheet((s) => (s === "low" ? "half" : s));
    panelRef.current?.querySelector<HTMLElement>("[data-panel-heading], a, button:not([data-grab])")?.focus();
  }, []);
  const cannotDraw = useCallback(() => setCanDraw(false), []);

  const askArrange = async (): Promise<void> => {
    const ok = await confirm({
      title: "Arrange the map again?",
      description: "Everything will move to a new place.",
      confirmLabel: "Arrange again",
      destructive: false,
    });
    if (ok) arrangeAgain();
  };

  const filled = model !== null && model.entries.length > 0;
  const showList = listOpen || !canDraw;
  const cut = model !== null && (model.entriesTotal > model.entries.length || model.itemsTotal > model.items.length);
  const name = model ? choiceName(model, choice) : null;
  const missing = model ? missingFrom(model, choice) : null;
  const kinds = model ? KIND_ORDER.filter((k) => model.entries.some((e) => e.kind === k)) : [];
  const trailShows = trail.length > 1;
  // With nothing chosen the map gets more of a phone's screen.
  const sheetHeight = sheet === "half" && choice.type === "none" ? "[--sheet:28%]" : SHEET_HEIGHT[sheet];

  return (
    <section data-testid="map-page" className={`flex flex-col ${filled ? "h-full min-h-[32rem]" : ""}`}>
      <div className="-mb-3 shrink-0">
        <PageHeader
          title="Map"
          docs={pageDocs("map")}
          info={help.map.about}
          action={
            filled ? (
              <div className="flex gap-2">
                <Button variant="outline" onClick={() => choose(surprise(model, choice.type === "item" ? choice.key : ""))}>
                  Surprise me
                </Button>
                <Button variant={showList ? "default" : "outline"} aria-pressed={showList} disabled={!canDraw} onClick={() => setListOpen((v) => !v)}>
                  List
                </Button>
                <DropdownMenu>
                  <DropdownMenuTrigger render={<Button variant="outline" size="icon" aria-label="Map options" />}>
                    <Ellipsis aria-hidden="true" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="w-48">
                    <DropdownMenuItem className="pointer-coarse:min-h-[44px]" disabled={!places} onClick={() => void askArrange()}>
                      Arrange again
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            ) : undefined
          }
        />
      </div>

      {q.isPending && (
        <LoadingPlaceholder label="Loading…">
          <SkeletonText lines={5} />
        </LoadingPlaceholder>
      )}
      {q.isError && !model && (
        <ErrorState title="Couldn't load the map." message="Please try again in a moment." onRetry={() => void q.refetch()} doctorHint={false} />
      )}
      {model && !filled && (
        <EmptyState
          title="Nothing on the map yet"
          helperText="Add documents, chat, or write a note. The people, organisations, projects and ideas Lumogis finds in them appear here."
          actions={[{ label: "Add documents", href: "/documents", primary: true }]}
        />
      )}

      {filled && (
        <>
          <div className="mb-2 shrink-0">
            <MapSearch
              model={model}
              label="Find on the map"
              placeholder="Find a name or title"
              onPick={(hit) => chooseTarget(hit.type === "entry" ? { entry: hit.index } : { item: hit.index })}
            />
          </div>
          {cut && (
            <p className="m-0 mb-2 shrink-0 text-xs text-muted-foreground">
              The map shows the 3,000 entries mentioned most and the newest 10,000 documents, chats and notes.
            </p>
          )}
          {grownALot && (
            <div role="status" className="mb-2 flex shrink-0 flex-wrap items-center gap-2 rounded-lg border bg-card px-3 py-1.5 text-sm">
              <span>The map has grown a lot. Arrange it again?</span>
              <Button variant="outline" size="sm" onClick={() => void askArrange()}>
                Arrange again
              </Button>
              <Button variant="ghost" size="icon-sm" aria-label="Dismiss" className="ml-auto" onClick={dismissGrown}>
                <X aria-hidden="true" />
              </Button>
            </div>
          )}

          <div
            className={`relative -mx-4 -mb-4 min-h-0 flex-1 overflow-hidden border-t lg:m-0 lg:grid lg:grid-cols-[minmax(0,1fr)_22rem] lg:grid-rows-[minmax(0,1fr)] lg:rounded-xl lg:border ${sheetHeight}`}
          >
            <div ref={mapRef} className="absolute inset-0 overflow-hidden lg:relative">
              {canDraw && geometry && (
                <div className={showList ? "invisible" : undefined}>
                  <MapCanvas
                    ref={canvasRef}
                    geometry={geometry}
                    light={light}
                    chosen={chosen}
                    hiddenKinds={hiddenKinds}
                    // An entry that only the next answer brings is flown to when it arrives.
                    choiceKey={chosen || light ? address : ""}
                    arrangement={arrangement}
                    coveredBelow={coveredBelow}
                    controls={controls}
                    layoutKey={`${sheet} ${trailShows}`}
                    onChoose={chooseTarget}
                    onOpenPanel={openPanel}
                    onUnavailable={cannotDraw}
                  />
                </div>
              )}
              {canDraw && !geometry && !showList && (
                <p role="status" className="m-0 p-4 text-sm text-muted-foreground">
                  Arranging the map…
                </p>
              )}
              {showList ? (
                <div className="absolute inset-x-0 top-0 bottom-(--sheet) overflow-auto bg-background p-4 lg:bottom-0">
                  <MapList model={model} onPick={(id) => choose({ type: "entry", id })} />
                </div>
              ) : (
                <>
                  {trailShows && (
                    <nav data-map-controls aria-label="Where you have been" className="absolute inset-x-2 top-2 flex gap-1.5 overflow-x-auto">
                      {trail.map((t) => (
                        <Button
                          key={t.address}
                          variant="outline"
                          size="sm"
                          aria-current={t.address === address ? "true" : undefined}
                          className={`max-w-48 shrink-0 ${t.address === address ? "border-ring bg-accent-soft" : "bg-card"}`}
                          onClick={() => choose(t.choice)}
                        >
                          <span className="truncate">{choiceName(model, t.choice) ?? "Unknown"}</span>
                        </Button>
                      ))}
                    </nav>
                  )}
                  <div
                    data-map-controls
                    role="group"
                    aria-label="Kinds to show"
                    className={`absolute inset-x-2 top-2 gap-1.5 overflow-x-auto p-0.5 lg:top-auto lg:right-16 lg:bottom-2 lg:flex lg:flex-wrap ${trailShows ? "hidden" : "flex"}`}
                  >
                    {kinds.map((kind) => {
                      const on = !hiddenKinds.has(kind);
                      return (
                        <Button
                          key={kind}
                          variant="outline"
                          size="sm"
                          aria-pressed={on}
                          className={`shrink-0 bg-card ${on ? "" : "text-muted-foreground line-through"}`}
                          onClick={() =>
                            setHiddenKinds((hidden) => new Set(on ? [...hidden, kind] : [...hidden].filter((k) => k !== kind)))
                          }
                        >
                          <KindMark kind={kind} />
                          {KIND_LABELS[kind]}
                        </Button>
                      );
                    })}
                  </div>
                  <div
                    data-map-controls
                    className={`absolute right-2 bottom-[calc(var(--sheet)+0.5rem)] flex flex-col gap-1.5 lg:bottom-2 lg:flex ${sheet === "tall" ? "hidden" : ""}`}
                  >
                    <Button variant="outline" size="icon" className="bg-card" aria-label="Zoom in" onClick={() => canvasRef.current?.zoomBy(1.5)}>
                      <Plus aria-hidden="true" />
                    </Button>
                    <Button variant="outline" size="icon" className="bg-card" aria-label="Zoom out" onClick={() => canvasRef.current?.zoomBy(0.67)}>
                      <Minus aria-hidden="true" />
                    </Button>
                    <Button
                      variant="outline"
                      size="icon"
                      className="bg-card"
                      aria-label="Show the whole map"
                      onClick={() => {
                        choose({ type: "none" });
                        canvasRef.current?.showAll();
                      }}
                    >
                      <Maximize2 aria-hidden="true" />
                    </Button>
                  </div>
                </>
              )}
            </div>
            <aside
              ref={panelRef}
              aria-label="Details"
              className={`absolute inset-x-0 bottom-0 z-20 h-(--sheet) rounded-t-2xl border-t bg-background px-4 pb-4 shadow-lg lg:static lg:h-auto lg:overflow-y-auto lg:rounded-none lg:border-t-0 lg:border-l lg:pt-4 lg:shadow-none ${sheet === "low" ? "overflow-hidden" : "overflow-y-auto"}`}
            >
              <Button
                variant="ghost"
                data-grab
                aria-label="Make this panel larger or smaller"
                className="sticky top-0 z-10 flex h-11 w-full rounded-none bg-background px-0 lg:hidden"
                onClick={() => setSheet((s) => NEXT_SHEET[s])}
              >
                <span aria-hidden="true" className="h-1.5 w-11 rounded-full bg-input" />
              </Button>
              <MapPanel model={model} choice={choice} onChoose={chooseInPanel} />
            </aside>
          </div>
          <p aria-live="polite" className="sr-only">
            {name ? `${name} chosen` : missing ? missingText(missing) : "Whole map"}
          </p>
        </>
      )}
      {dialog}
    </section>
  );
}
