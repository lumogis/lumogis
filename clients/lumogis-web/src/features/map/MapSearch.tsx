// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Find anything on the map: a combobox over entry names and item titles (or entries only,
// to pick the other end of a way).

import { useEffect, useId, useState, type KeyboardEvent } from "react";

import { Input } from "@/components/ui/input";
import { formatMentionDate } from "../entities/EntityMentions";
import { KIND_LABELS } from "../entities/kindLabels";
import { searchMap, type MapModel, type SearchHit } from "./mapModel";

export interface MapSearchProps {
  model: MapModel;
  label: string;
  placeholder: string;
  entriesOnly?: boolean;
  autoFocus?: boolean;
  onPick: (hit: SearchHit) => void;
}

const ITEM_NAMES = { document: "Document", chat: "Chat", note: "Note" } as const;

export function MapSearch({ model, label, placeholder, entriesOnly = false, autoFocus, onPick }: MapSearchProps): JSX.Element {
  const listId = useId();
  const [text, setText] = useState("");
  const [highlighted, setHighlighted] = useState(0);
  const [dismissed, setDismissed] = useState(false);

  const found = searchMap(model, text, entriesOnly ? Infinity : 12);
  const hits = entriesOnly ? found.filter((h) => h.type === "entry").slice(0, 12) : found;
  const open = !dismissed && text.trim().length > 0;
  const active = Math.min(highlighted, hits.length - 1);

  // The arrow keys move the highlight, so the list has to follow.
  useEffect(() => {
    if (open) document.getElementById(`${listId}-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [open, active, listId]);

  const pick = (hit: SearchHit): void => {
    setText("");
    setDismissed(true);
    onPick(hit);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>): void => {
    if (!open) {
      if (e.key === "ArrowDown" && text.trim()) {
        e.preventDefault();
        setHighlighted(0);
        setDismissed(false);
      }
      return;
    }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = active + (e.key === "ArrowDown" ? 1 : -1);
      setHighlighted(hits.length ? (next + hits.length) % hits.length : 0);
    } else if (e.key === "Enter") {
      e.preventDefault();
      const chosen = hits[active];
      if (chosen) pick(chosen);
    } else if (e.key === "Escape") {
      e.preventDefault();
      setDismissed(true);
    }
  };

  return (
    <div className="relative w-full lg:max-w-sm">
      <Input
        type="search"
        aria-label={label}
        placeholder={placeholder}
        value={text}
        autoFocus={autoFocus}
        autoComplete="off"
        role="combobox"
        aria-expanded={open}
        aria-autocomplete="list"
        aria-controls={listId}
        aria-activedescendant={open && hits[active] ? `${listId}-${active}` : undefined}
        className="h-11 text-base"
        onChange={(e) => {
          setText(e.target.value);
          setHighlighted(0);
          setDismissed(false);
        }}
        onKeyDown={onKeyDown}
        onBlur={() => setDismissed(true)}
      />
      <ul
        id={listId}
        role="listbox"
        aria-label={label}
        hidden={!open || hits.length === 0}
        className="absolute inset-x-0 top-full z-30 m-0 mt-1 max-h-80 list-none overflow-y-auto rounded-lg border bg-popover p-1 text-sm text-popover-foreground shadow-md"
      >
        {open &&
          hits.map((hit, i) => {
            const entry = hit.type === "entry" ? model.entries[hit.index]! : null;
            const item = hit.type === "item" ? model.items[hit.index]! : null;
            return (
              <li
                key={`${hit.type}:${hit.index}`}
                id={`${listId}-${i}`}
                role="option"
                aria-selected={i === active}
                className="cursor-pointer rounded-md px-2 py-1.5 break-words aria-selected:bg-accent aria-selected:text-accent-foreground pointer-coarse:min-h-[44px]"
                // onMouseDown, not onClick: click comes after blur, when the list has closed.
                onMouseDown={(e) => {
                  e.preventDefault();
                  pick(hit);
                }}
              >
                {entry ? entry.name : item!.title}
                <span className="block text-xs text-muted-foreground">
                  {entry ? KIND_LABELS[entry.kind] : `${ITEM_NAMES[item!.kind]}, ${formatMentionDate(item!.read_at)}`}
                </span>
              </li>
            );
          })}
      </ul>
      {open && hits.length === 0 && (
        <p role="status" className="absolute inset-x-0 top-full z-30 m-0 mt-1 rounded-lg border bg-popover px-3 py-2 text-sm shadow-md">
          Nothing found
        </p>
      )}
    </div>
  );
}
