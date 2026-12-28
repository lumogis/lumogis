// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1146 — the Email page's filter: one button per category of the viewer, and,
// inside the picked one, one per label that occurs there.
import type { EmailSignalRow } from "../../api/emailSources";
import type { CategoryItem } from "../../api/meEmailLabels";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { labelsIn, type CategoryPick } from "./categoryPick";
import { effectiveLane } from "./triage";

/** Toggle value standing for "no filter" (slugs never start with `_`). */
const ALL = "__all__";

function Pills({
  name,
  value,
  onPick,
  items,
}: {
  name: string;
  value: string | null;
  onPick: (value: string | null) => void;
  items: { slug: string; label: string }[];
}): JSX.Element {
  return (
    <ToggleGroup
      variant="outline"
      size="sm"
      spacing={1}
      aria-label={name}
      className="flex-wrap"
      value={[value ?? ALL]}
      onValueChange={(next: unknown[]) => {
        // Pressing the selected pill again would clear the group; keep it.
        const picked = next[0];
        if (typeof picked !== "string") return;
        onPick(picked === ALL ? null : picked);
      }}
    >
      <ToggleGroupItem value={ALL} className="rounded-full">
        All
      </ToggleGroupItem>
      {items.map((c) => (
        <ToggleGroupItem
          key={c.slug}
          value={c.slug}
          className="rounded-full"
          data-category-slug={c.slug}
        >
          {c.label}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  );
}

export function CategoryFilter({
  signals,
  taxonomy,
  pick,
  onPick,
}: {
  signals: EmailSignalRow[];
  taxonomy: CategoryItem[];
  pick: CategoryPick;
  onPick: (pick: CategoryPick) => void;
}): JSX.Element | null {
  const categories = taxonomy.filter((c) => !c.parent && c.enabled);
  if (categories.length === 0 || !signals.some((s) => s.top_category)) return null;

  const open = signals.filter((s) => ["needs_you", "good_to_know"].includes(effectiveLane(s)));
  const picked = categories.find((c) => c.slug === pick.category);
  const labels = picked ? labelsIn(signals, taxonomy, picked.slug) : [];

  return (
    <div className="flex flex-col gap-2">
      <Pills
        name="Category filters"
        value={pick.category}
        onPick={(category) => onPick({ category, label: null })}
        items={categories.map((c) => ({
          slug: c.slug,
          label: `${c.label} ${open.filter((s) => s.top_category === c.slug).length}`,
        }))}
      />
      {picked && labels.length > 0 ? (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="text-sm text-muted-foreground">Labels in {picked.label}:</span>
          <Pills
            name={`Labels in ${picked.label}`}
            value={pick.label}
            onPick={(label) => onPick({ category: picked.slug, label })}
            items={labels}
          />
        </div>
      ) : null}
    </div>
  );
}
