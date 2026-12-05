// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "‹ 2/3 ›": switch between the versions of an edited question or a regenerated answer
// (LUM-1014). Presentational: the page calls Core's /branch and redraws.

import { ChevronLeft, ChevronRight } from "lucide-react";

import { Button } from "../../components/ui/button";

export interface BranchSwitcherProps {
  /** 1-based position of the shown version. */
  index: number;
  count: number;
  /** "Version" for an edited question, "Answer" for regenerated answers. */
  label: "Version" | "Answer";
  disabled?: boolean;
  onPrevious(): void;
  onNext(): void;
}

const BTN = "size-6 text-muted-foreground";

export function BranchSwitcher({ index, count, label, disabled = false, onPrevious, onNext }: BranchSwitcherProps) {
  return (
    <span className="inline-flex items-center gap-0.5 text-xs text-muted-foreground" data-testid="branch-switcher">
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        className={BTN}
        aria-label="Previous version"
        disabled={disabled || index <= 1}
        onClick={onPrevious}
      >
        <ChevronLeft className="size-4" aria-hidden="true" />
      </Button>
      <span aria-hidden="true">
        {index}/{count}
      </span>
      <span className="sr-only">
        {label} {index} of {count}
      </span>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        className={BTN}
        aria-label="Next version"
        disabled={disabled || index >= count}
        onClick={onNext}
      >
        <ChevronRight className="size-4" aria-hidden="true" />
      </Button>
    </span>
  );
}
