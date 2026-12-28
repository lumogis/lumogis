// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — "Move": the categories with their labels, to move one mail or a selection.
import { ChevronDown } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

import type { CategoryItem } from "../../api/meEmailLabels";

/** Mail Lumogis isn't sure about. It can't be chosen as a place. */
const UNSURE = "other";

export interface MoveMenuProps {
  taxonomy: CategoryItem[];
  /** Where the mail is now: ticked, and can't be chosen. Not set for a selection. */
  current?: string;
  onMove: (to: string) => void;
  disabled?: boolean;
  label?: string;
}

export function MoveMenu({
  taxonomy,
  current,
  onMove,
  disabled = false,
  label = "Move",
}: MoveMenuProps): JSX.Element | null {
  const usable = taxonomy.filter((c) => c.enabled && c.slug !== UNSURE);
  const places = usable
    .filter((c) => !c.parent)
    .flatMap((c) => [c, ...usable.filter((l) => l.parent === c.slug)]);
  if (places.length === 0) return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={<Button type="button" variant="outline" size="sm" disabled={disabled} />}
      >
        {label}
        <ChevronDown aria-hidden="true" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-auto min-w-48">
        <DropdownMenuRadioGroup value={current ?? ""} onValueChange={(v) => onMove(String(v))}>
          {places.map((c) => (
            <DropdownMenuRadioItem
              key={c.slug}
              value={c.slug}
              disabled={c.slug === current}
              closeOnClick
              className={`pointer-coarse:min-h-[44px] ${c.parent ? "pl-6" : ""}`}
            >
              {c.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
