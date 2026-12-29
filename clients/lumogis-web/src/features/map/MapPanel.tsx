// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Beside the map (under it on a phone): what is chosen, what it is linked to and why. Every
// action is a link or a button. Names and titles are rendered as text.

import { useState } from "react";
import { Link } from "react-router-dom";

import { legacyButtonClasses } from "../../components/buttonClasses";
import { Button } from "../../components/ui/button";
import { connectionWhyLine } from "../entities/connectionText";
import { formatMentionDate, mentionCountsSentence } from "../entities/EntityMentions";
import { itemHref } from "../entities/itemHref";
import { KIND_LABELS } from "../entities/kindLabels";
import { KindMark } from "./KindMark";
import {
  companions,
  findWay,
  itemKey,
  missingFrom,
  missingText,
  relatedItems,
  RELATED_LIT,
  type Companion,
  type MapChoice,
  type MapModel,
  someNames,
} from "./mapModel";
import { MapSearch } from "./MapSearch";

export interface MapPanelProps {
  model: MapModel;
  choice: MapChoice;
  onChoose: (choice: MapChoice) => void;
}

const FIRST_ROWS = 12;
const FIRST_ITEMS = 6;
const OVERVIEW_ROWS = 8;
const EXAMPLES = 3;
const ITEM_NAMES = { document: "Document", chat: "Chat", note: "Note" } as const;

const TEXT_LINK =
  "inline-block max-w-full text-left break-words text-accent-text underline underline-offset-2 pointer-coarse:min-h-[44px] pointer-coarse:py-2.5";
const TEXT_BUTTON = `${TEXT_LINK} h-auto shrink justify-start rounded-sm border-0 p-0 font-normal whitespace-normal pointer-coarse:py-2.5`;
const ROWS = "m-0 flex list-none flex-col divide-y divide-border p-0";
const SUB = "m-0 text-xs text-muted-foreground";

function TextButton({ onClick, children }: { onClick: () => void; children: React.ReactNode }): JSX.Element {
  return (
    <Button variant="link" className={TEXT_BUTTON} onClick={onClick}>
      {children}
    </Button>
  );
}

function inItems(model: MapModel, items: number[]): string {
  const counts = { document: 0, chat: 0, note: 0, ai_tool: 0 };
  for (const i of items) counts[model.items[i]!.kind] += 1;
  return mentionCountsSentence(counts).replace(/, ([^,]*)$/, " and $1");
}

function Heading({ children }: { children: React.ReactNode }): JSX.Element {
  return (
    <h2 tabIndex={-1} data-panel-heading className="m-0 break-words text-xl leading-tight font-bold">
      {children}
    </h2>
  );
}

function ItemRow({ model, item, note, onChoose }: { model: MapModel; item: number; note?: string; onChoose: MapPanelProps["onChoose"] }): JSX.Element {
  const it = model.items[item]!;
  return (
    <li className="py-1.5 text-sm break-words">
      <TextButton onClick={() => onChoose({ type: "item", key: itemKey(it) })}>{it.title}</TextButton>
      <p className={SUB}>
        {ITEM_NAMES[it.kind]}, {formatMentionDate(it.read_at)}
      </p>
      {note && <p className={SUB}>{note}</p>}
    </li>
  );
}

function EntryButton({ model, entry, onChoose }: { model: MapModel; entry: number; onChoose: MapPanelProps["onChoose"] }): JSX.Element {
  const e = model.entries[entry]!;
  return (
    <span className="flex items-center gap-2">
      <KindMark kind={e.kind} />
      <TextButton onClick={() => onChoose({ type: "entry", id: e.id })}>{e.name}</TextButton>
    </span>
  );
}

function CompanionRow({ model, companion, onChoose }: { model: MapModel; companion: Companion; onChoose: MapPanelProps["onChoose"] }): JSX.Element {
  return (
    <li className="py-1.5 text-sm break-words" data-testid="map-companion">
      <EntryButton model={model} entry={companion.entry} onChoose={onChoose} />
      <p className={SUB}>{connectionWhyLine({ shared: companion.shared, last_shared_at: companion.lastReadAt })}</p>
      <p className="m-0 text-xs">
        {companion.items.slice(0, EXAMPLES).map((i, n) => (
          <span key={i}>
            {n > 0 && <span className="text-muted-foreground"> · </span>}
            <TextButton onClick={() => onChoose({ type: "item", key: itemKey(model.items[i]!) })}>{model.items[i]!.title}</TextButton>
          </span>
        ))}
      </p>
    </li>
  );
}

function EntryPanel({ model, entry, onChoose }: { model: MapModel; entry: number; onChoose: MapPanelProps["onChoose"] }): JSX.Element {
  const e = model.entries[entry]!;
  const [allLinks, setAllLinks] = useState(false);
  const [allItems, setAllItems] = useState(false);
  const [picking, setPicking] = useState(false);
  const linked = companions(model, entry);
  const items = model.itemsOfEntry[entry]!;
  const aliases = e.aliases ?? [];
  return (
    <>
      <p className="m-0 flex items-center gap-2 text-sm text-muted-foreground">
        <KindMark kind={e.kind} />
        {KIND_LABELS[e.kind]}
      </p>
      <Heading>{e.name}</Heading>
      {aliases.length > 0 && <p className="m-0 text-sm break-words text-muted-foreground">also: {aliases.join(", ")}</p>}
      <p className="m-0 text-sm">In {inItems(model, items)}.</p>
      <div className="flex flex-wrap gap-2">
        <Link to={`/entities/${encodeURIComponent(e.id)}`} className={legacyButtonClasses("secondary", "md")}>
          Open entry
        </Link>
        <Button variant="outline" aria-expanded={picking} onClick={() => setPicking((v) => !v)}>
          Show the way to …
        </Button>
      </div>
      {picking && (
        <MapSearch
          model={model}
          entriesOnly
          autoFocus
          label="Show the way to"
          placeholder="Type a name"
          onPick={(hit) => onChoose({ type: "way", from: e.id, to: model.entries[hit.index]!.id })}
        />
      )}
      <h3 className="m-0 mt-2">Connected to</h3>
      {linked.length === 0 && <p className="m-0 text-sm text-muted-foreground">No connections yet.</p>}
      <ul role="list" className={ROWS}>
        {(allLinks ? linked : linked.slice(0, FIRST_ROWS)).map((c) => (
          <CompanionRow key={c.entry} model={model} companion={c} onChoose={onChoose} />
        ))}
      </ul>
      {!allLinks && linked.length > FIRST_ROWS && (
        <Button variant="outline" onClick={() => setAllLinks(true)}>
          Show all {linked.length} connections
        </Button>
      )}
      <h3 className="m-0 mt-2">Documents, chats and notes</h3>
      <ul role="list" className={ROWS}>
        {(allItems ? items : items.slice(0, FIRST_ITEMS)).map((i) => (
          <ItemRow key={i} model={model} item={i} onChoose={onChoose} />
        ))}
      </ul>
      {!allItems && items.length > FIRST_ITEMS && (
        <Button variant="outline" onClick={() => setAllItems(true)}>
          Show all {items.length}
        </Button>
      )}
    </>
  );
}

function ItemPanel({ model, item, onChoose }: { model: MapModel; item: number; onChoose: MapPanelProps["onChoose"] }): JSX.Element {
  const it = model.items[item]!;
  const related = relatedItems(model, item).slice(0, RELATED_LIT);
  return (
    <>
      <p className="m-0 text-sm text-muted-foreground">{ITEM_NAMES[it.kind]}</p>
      <Heading>{it.title}</Heading>
      <p className="m-0 text-sm text-muted-foreground">Read by Lumogis on {formatMentionDate(it.read_at)}</p>
      <div>
        <Link to={itemHref(it)} className={legacyButtonClasses("primary", "md")}>
          Open
        </Link>
      </div>
      <h3 className="m-0 mt-2">Who and what is in it</h3>
      <ul role="list" className={ROWS}>
        {it.entries.map((e) => (
          <li key={e} className="py-1.5 text-sm break-words">
            <EntryButton model={model} entry={e} onChoose={onChoose} />
          </li>
        ))}
      </ul>
      <h3 className="m-0 mt-2">Related</h3>
      {related.length === 0 && <p className="m-0 text-sm text-muted-foreground">Nothing else mentions them.</p>}
      <ul role="list" className={ROWS}>
        {related.map((r) => (
          <ItemRow
            key={r.item}
            model={model}
            item={r.item}
            note={`Both mention ${someNames(r.both.map((e) => model.entries[e]!.name))}`}
            onChoose={onChoose}
          />
        ))}
      </ul>
    </>
  );
}

function WayPanel({ model, from, to, onChoose }: { model: MapModel; from: number; to: number; onChoose: MapPanelProps["onChoose"] }): JSX.Element {
  const hops = findWay(model, from, to);
  const name = (e: number): string => model.entries[e]!.name;
  let summary: string;
  if (from === to) summary = "That is the same entry twice.";
  else if (!hops) summary = `No way found between ${name(from)} and ${name(to)}.`;
  else if (hops.length === 1) summary = "They appear together.";
  else summary = `${hops.length} steps.`;
  return (
    <>
      <Heading>
        {name(from)} to {name(to)}
      </Heading>
      <p className="m-0 text-sm text-muted-foreground">{summary}</p>
      {hops && hops.length > 0 && (
        <ol className={ROWS}>
          {hops.map((hop) => {
            const item = model.items[hop.items[0]!]!;
            return (
              <li key={hop.to} className="py-1.5 text-sm break-words" data-testid="map-hop">
                <EntryButton model={model} entry={hop.from} onChoose={onChoose} />
                <p className={SUB}>and {name(hop.to)} are both in</p>
                <TextButton onClick={() => onChoose({ type: "item", key: itemKey(item) })}>{item.title}</TextButton>
                <p className={SUB}>
                  {ITEM_NAMES[item.kind]}, {formatMentionDate(item.read_at)}
                  {hop.items.length > 1 ? `, and ${hop.items.length - 1} more` : ""}
                </p>
              </li>
            );
          })}
          <li className="py-1.5 text-sm">
            <EntryButton model={model} entry={to} onChoose={onChoose} />
          </li>
        </ol>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" onClick={() => onChoose({ type: "entry", id: model.entries[from]!.id })}>
          Back to {name(from)}
        </Button>
      </div>
    </>
  );
}

function Overview({ model, onChoose }: { model: MapModel; onChoose: MapPanelProps["onChoose"] }): JSX.Element {
  return (
    <>
      <Heading>
        {model.entries.length.toLocaleString("en-AU")} {model.entries.length === 1 ? "entry" : "entries"}
      </Heading>
      <p className="m-0 text-sm text-muted-foreground">Tap a name on the map, or start here. Zoom in to see single documents, chats and notes.</p>
      <h3 className="m-0 mt-2">Most mentioned</h3>
      <ul role="list" className={ROWS}>
        {model.entries.slice(0, OVERVIEW_ROWS).map((e, i) => (
          <li key={e.id} className="py-1.5 text-sm break-words">
            <EntryButton model={model} entry={i} onChoose={onChoose} />
          </li>
        ))}
      </ul>
      <p className={SUB}>
        Entries with no document, chat or note that you can open are not on the map. You find them under{" "}
        <Link to="/entities" className={TEXT_LINK}>
          What Lumogis knows
        </Link>
        .
      </p>
    </>
  );
}

/** An address that points at something the map does not have. */
function Missing({ choice }: { choice: MapChoice }): JSX.Element {
  let link = { to: "/entities", label: "Open What Lumogis knows" };
  if (choice.type === "item") {
    const [kind, ...rest] = choice.key.split(":");
    if (kind === "document" || kind === "chat" || kind === "note") {
      link = { to: itemHref({ kind, ref_id: rest.join(":") }), label: "Open it" };
    }
  } else if (choice.type === "entry") link = { to: `/entities/${encodeURIComponent(choice.id)}`, label: "Open the entry" };
  return (
    <>
      {/* Announced by the page's live region. */}
      <p className="m-0 text-sm">{missingText(choice)}</p>
      <Link to={link.to} className={TEXT_LINK}>
        {link.label}
      </Link>
    </>
  );
}

export function MapPanel({ model, choice, onChoose }: MapPanelProps): JSX.Element {
  let body: JSX.Element;
  const missing = missingFrom(model, choice);
  if (missing) body = <Missing choice={missing} />;
  else if (choice.type === "entry") {
    body = <EntryPanel key={choice.id} model={model} entry={model.entryById.get(choice.id)!} onChoose={onChoose} />;
  } else if (choice.type === "item") {
    body = <ItemPanel model={model} item={model.itemByKey.get(choice.key)!} onChoose={onChoose} />;
  } else if (choice.type === "way") {
    body = <WayPanel model={model} from={model.entryById.get(choice.from)!} to={model.entryById.get(choice.to)!} onChoose={onChoose} />;
  } else body = <Overview model={model} onChoose={onChoose} />;
  return (
    <div data-testid="map-panel" className="flex flex-col gap-2 [&>*]:shrink-0">
      {body}
    </div>
  );
}
