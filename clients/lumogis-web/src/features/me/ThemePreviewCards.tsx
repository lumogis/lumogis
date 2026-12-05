// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 (item 12) — Look and feel as three preview cards: Light, Dark and System, one
// radio group named "Theme" (the name the old segmented toggle had). Each card is a small
// static mock (a header bar, two text lines and a bubble) drawn with FIXED light or dark
// colours, so it shows that theme whatever the page is in; System is split light/dark.

import { Radio as RadioPrimitive } from "@base-ui/react/radio";
import { useState } from "react";

import { RadioGroup } from "../../components/ui/radio-group";
import { cn } from "../../lib/utils";
import { getStoredTheme, setStoredTheme, type ThemeMode } from "../../design/theme";

const LIGHT = { bg: "bg-[#ffffff]", bar: "bg-[#e7e5e4]", line: "bg-[#d6d3d1]", bubble: "bg-[#dbeafe]" };
const DARK = { bg: "bg-[#1c1917]", bar: "bg-[#292524]", line: "bg-[#44403c]", bubble: "bg-[#1e3a8a]" };

function Mock({ palette }: { palette: typeof LIGHT }) {
  return (
    <span className={cn("flex h-full w-full flex-col gap-1.5 p-2", palette.bg)}>
      <span className={cn("h-2 w-full rounded-sm", palette.bar)} />
      <span className={cn("h-1.5 w-3/4 rounded-full", palette.line)} />
      <span className={cn("h-1.5 w-1/2 rounded-full", palette.line)} />
      <span className={cn("mt-auto ml-auto h-3 w-1/2 rounded-md", palette.bubble)} />
    </span>
  );
}

const CARDS: ReadonlyArray<{ mode: ThemeMode; label: string }> = [
  { mode: "light", label: "Light" },
  { mode: "dark", label: "Dark" },
  { mode: "system", label: "System" },
];

export function ThemePreviewCards(): JSX.Element {
  const [mode, setMode] = useState<ThemeMode>(() => getStoredTheme());
  return (
    <RadioGroup
      aria-label="Theme"
      value={mode}
      onValueChange={(next) => {
        const value = next as ThemeMode;
        setMode(value);
        setStoredTheme(value); // writes the choice and applies it to <html>
      }}
      className="grid-cols-3 gap-3"
      data-testid="theme-preview-cards"
    >
      {CARDS.map((c) => (
        <RadioPrimitive.Root
          key={c.mode}
          value={c.mode}
          aria-label={c.label}
          className="group flex min-h-[44px] flex-col items-stretch gap-2 rounded-xl border border-border bg-card p-2 text-left outline-none transition-colors hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50 data-checked:border-primary data-checked:ring-2 data-checked:ring-primary/40"
        >
          <span
            aria-hidden="true"
            className="flex aspect-[4/3] w-full overflow-hidden rounded-lg border border-border"
          >
            {c.mode === "system" ? (
              <>
                <span className="w-1/2 overflow-hidden">
                  <Mock palette={LIGHT} />
                </span>
                <span className="w-1/2 overflow-hidden">
                  <Mock palette={DARK} />
                </span>
              </>
            ) : (
              <Mock palette={c.mode === "dark" ? DARK : LIGHT} />
            )}
          </span>
          <span aria-hidden="true" className="text-center text-sm font-medium">
            {c.label}
          </span>
        </RadioPrimitive.Root>
      ))}
    </RadioGroup>
  );
}
