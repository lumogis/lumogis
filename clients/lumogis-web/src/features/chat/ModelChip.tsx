// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The model choice inside the chat composer (LUM-993 Decision 9). A native
// <select> styled as a chip, not a custom list: phones then show their own
// picker, and it stays the combobox named "Model" that the chat tests use.
// A model that cannot be used is listed but disabled, with the reason after
// its name (LUM-881).
//
// LUM-1047: the visible chip is a friendly name ("Local · Llama 3.2") over a transparent
// 16 px <select>, so a tap opens the native picker, iOS does not zoom on focus, and the chip
// can stay small. In the one-row phone composer the loading text and the error sentence
// move to screen readers only (`@max-[559px]:sr-only`: the chip lives inside the composer
// container, so the container variant always resolves) and Retry keeps its alert icon.

import { ChevronDown, CircleAlert, LoaderCircle } from "lucide-react";

import type { ModelDescriptor } from "../../api/models";
import { Button } from "../../components/ui/button";
import { cn } from "@/lib/utils";
import { modelLabel } from "./answerMeta";

export interface ModelChipProps {
  models: ModelDescriptor[];
  value: string;
  onChange: (id: string) => void;
  disabled?: boolean;
  /** A plain sentence (from `describeError`), shown beside Retry; null when the models loaded. */
  error: string | null;
  onRetry: () => void;
  className?: string;
}

/** Option suffix for a disabled model; an unknown or missing reason reads "unavailable". */
function disabledSuffix(m: ModelDescriptor): string {
  if (m.enabled) return "";
  switch (m.disabled_reason) {
    case "privacy_mode":
      return " — off (privacy mode)";
    case "no_credentials":
      return " — no API key";
    case "optional_disabled":
      return " — not turned on";
    default:
      return " — unavailable";
  }
}

export function ModelChip({ models, value, onChange, disabled = false, error, onRetry, className }: ModelChipProps): JSX.Element {
  if (error !== null) {
    return (
      <div
        className={cn("flex min-w-0 items-center gap-1 text-xs text-destructive", className)}
        role="alert"
        title={error}
      >
        <span className="truncate @max-[559px]:sr-only">{error}</span>
        <Button variant="ghost" size="xs" onClick={onRetry}>
          <CircleAlert aria-hidden="true" />
          Retry
        </Button>
      </div>
    );
  }
  if (models.length === 0) {
    return (
      <span className={cn("inline-flex items-center gap-1.5 px-2 text-xs text-muted-foreground", className)} aria-busy="true">
        <LoaderCircle className="size-3.5 animate-spin" aria-hidden="true" />
        <span className="@max-[559px]:sr-only">Loading models…</span>
      </span>
    );
  }
  const chipText = modelLabel(value, models) ?? "Choose a model";
  return (
    <span
      className={cn(
        "relative inline-flex h-8 min-w-0 max-w-full items-center rounded-full border border-border text-[13px] font-medium text-foreground hover:bg-muted has-[select:focus-visible]:ring-3 has-[select:focus-visible]:ring-inset has-[select:focus-visible]:ring-ring/50 pointer-coarse:h-[44px]",
        disabled && "opacity-60",
        className,
      )}
    >
      <span aria-hidden="true" className="min-w-0 truncate py-0 pr-7 pl-3">
        {chipText}
      </span>
      <select
        aria-label="Model"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        className="absolute inset-0 h-full w-full cursor-pointer appearance-none text-[16px] opacity-0 outline-none disabled:cursor-default"
      >
        {models.map((m) => (
          <option key={m.id} value={m.id} disabled={!m.enabled}>
            {m.label}
            {m.is_local ? " (local)" : ""}
            {disabledSuffix(m)}
          </option>
        ))}
      </select>
      <ChevronDown className="pointer-events-none absolute top-1/2 right-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
    </span>
  );
}
