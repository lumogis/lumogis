// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The model choice inside the chat composer (LUM-993 Decision 9). A native
// <select> styled as a chip, not a custom list: phones then show their own
// picker, and it stays the combobox named "Model" that the chat tests use.
//
// LUM-1047: the visible chip is a friendly name over a transparent 16 px <select>, so a tap
// opens the native picker, iOS does not zoom on focus, and the chip can stay small. The
// composer shows it in full only when it is open (two rows) or at 560 px and up, where there is
// room for the loading text and the error sentence; at rest on a phone the composer hides the
// whole chip (`sr-only`, still reachable) — LUM-1047 fix pass.
//
// LUM-1047 fix pass 2: the picker lists usable models only, in sections ("On this computer",
// "Subscription", "Online"; headings only with two or more), by name alone. The chip shows the
// name with a house (this computer) or cloud icon. Why a model is off is Settings → AI models'
// job now, which reverses LUM-881's in-picker reasons; the privacy-mode hint under the box
// (`PrivacyBlockedHint`) stays. With no usable model the chip is a link to Settings → AI models.
//
// LUM-878: "Auto" (Core picks the path and the model per question, on this computer first) is
// the first option, outside the sections. The chip shows it with a house: it starts here. Without
// a local model it shows a cloud, and no icon while Auto is off.

/* eslint-disable react-refresh/only-export-components -- the section rule lives beside the one picker that uses it (plan: move to features/models/ when a second surface needs it). */
import { ChevronDown, CircleAlert, Cloud, House, LoaderCircle } from "lucide-react";
import { useId } from "react";
import { Link } from "react-router-dom";

import { isAutoModel, type ModelDescriptor } from "../../api/models";
import { Button } from "../../components/ui/button";
import { cn } from "@/lib/utils";
import type { PickerModel } from "./cleaned/cleanedModels";

export interface ModelChipProps {
  models: PickerModel[];
  value: string;
  onChange: (id: string) => void;
  /** Auto answers online only: this home has no local model. */
  autoOnlineOnly?: boolean;
  disabled?: boolean;
  /** A plain sentence (from `describeError`), shown beside Retry; null when the models loaded. */
  error: string | null;
  onRetry: () => void;
  className?: string;
}

export type ModelSection = "local" | "subscription" | "online" | "cleaned";

const SECTION_ORDER: readonly ModelSection[] = ["local", "subscription", "online", "cleaned"];
const SECTION_LABEL: Record<ModelSection, string> = {
  local: "On this computer",
  subscription: "Subscription",
  online: "Online",
  cleaned: "Online, names and numbers hidden",
};

/** Which picker section a model belongs in. A local model is "local" whatever its flags. */
export function modelSection(m: PickerModel): ModelSection {
  if (m.is_local) return "local";
  // LUM-1127: every question to it is shown to the member first.
  if (m.cleaned === true) return "cleaned";
  return m.subscription === true ? "subscription" : "online";
}

/**
 * The picker's sections: usable models only, in section order, server order inside a section,
 * empty sections dropped. The single grouping rule for the chat picker; move it to
 * `features/models/` when Settings → AI models or task slots need the same sections.
 */
export function modelSections(
  models: PickerModel[],
): Array<{ key: ModelSection; label: string; models: PickerModel[] }> {
  return SECTION_ORDER.map((key) => ({
    key,
    label: SECTION_LABEL[key],
    models: models.filter((m) => m.enabled && !isAutoModel(m) && modelSection(m) === key),
  })).filter((s) => s.models.length > 0);
}

export const AUTO_ONLINE_ONLY_HINT =
  "Uses your online AI. Passages from your documents and your saved facts can go with a question; emails, photos and memories stay here.";

const CHIP_CLASS =
  "relative inline-flex h-8 min-w-0 max-w-full items-center rounded-full border border-border text-sm font-medium text-foreground hover:bg-muted pointer-coarse:h-[44px]";

export function ModelChip({
  models,
  value,
  onChange,
  autoOnlineOnly = false,
  disabled = false,
  error,
  onRetry,
  className,
}: ModelChipProps): JSX.Element {
  const hintId = useId();
  if (error !== null) {
    return (
      <div
        className={cn("flex min-w-0 items-center gap-1 text-xs text-destructive", className)}
        role="alert"
        title={error}
      >
        <span className="truncate">{error}</span>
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
        <span>Loading models…</span>
      </span>
    );
  }
  const sections = modelSections(models);
  if (sections.length === 0) {
    return (
      <Link
        to="/settings/models"
        aria-label="No model available — open Settings → AI models"
        className={cn(
          CHIP_CLASS,
          "px-3 text-muted-foreground focus-visible:ring-3 focus-visible:ring-ring focus-visible:outline-none",
          className,
        )}
      >
        <span className="min-w-0 truncate">No model available</span>
      </Link>
    );
  }
  // Not among the usable models: the chat's model was switched off (the move-off effect in
  // ChatPage has not run yet) or is unknown. A hidden, disabled first option keeps the native
  // select from showing another model as chosen.
  // Auto that is off and already chosen stays shown, so the chip never looks empty.
  const auto = models.find((m) => isAutoModel(m) && (m.enabled || m.id === value)) ?? null;
  const selected =
    (auto !== null && auto.id === value ? auto : null) ??
    sections.flatMap((s) => s.models).find((m) => m.id === value) ??
    null;
  const options = (list: ModelDescriptor[]) =>
    list.map((m) => (
      <option key={m.id} value={m.id}>
        {m.label}
      </option>
    ));
  const isAuto = selected !== null && isAutoModel(selected);
  // Auto that is off starts nowhere: no icon and no promise.
  const autoOff = isAuto && !selected.enabled;
  const Icon =
    selected === null || autoOff ? null : isAuto && autoOnlineOnly ? Cloud : isAuto || selected.is_local ? House : Cloud;
  return (
    <span
      className={cn(
        CHIP_CLASS,
        "has-[select:focus-visible]:ring-3 has-[select:focus-visible]:ring-inset has-[select:focus-visible]:ring-ring",
        disabled && "opacity-60",
        className,
      )}
    >
      <span aria-hidden="true" className="flex min-w-0 items-center gap-1.5 py-0 pr-7 pl-3">
        {Icon !== null && <Icon className="size-3.5 shrink-0" aria-hidden="true" />}
        <span className="min-w-0 truncate">{selected?.label ?? "Choose a model"}</span>
      </span>
      {selected !== null && (
        <span id={hintId} className="sr-only">
          {autoOff
            ? "Auto can't answer right now"
            : isAuto
            ? autoOnlineOnly
              ? AUTO_ONLINE_ONLY_HINT
              : "Starts on this computer, goes online only when needed"
            : selected.is_local
              ? "Runs on this computer"
              : selected.cleaned === true
                ? "Online, you check each question before it is sent"
                : "Online"}
        </span>
      )}
      <select
        aria-label="Model"
        aria-describedby={selected !== null ? hintId : undefined}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        className="absolute inset-0 h-full w-full cursor-pointer appearance-none text-[16px] opacity-0 outline-none disabled:cursor-default"
      >
        {selected === null && (
          <option value={value} disabled hidden>
            Choose a model
          </option>
        )}
        {auto !== null ? (
          <option value={auto.id} disabled={!auto.enabled}>
            {auto.label}
          </option>
        ) : null}
        {sections.length >= 2
          ? sections.map((s) => (
              <optgroup key={s.key} label={s.label}>
                {options(s.models)}
              </optgroup>
            ))
          : options(sections[0]!.models)}
      </select>
      <ChevronDown className="pointer-events-none absolute top-1/2 right-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
    </span>
  );
}
