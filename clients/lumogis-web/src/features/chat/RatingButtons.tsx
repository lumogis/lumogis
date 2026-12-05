// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Thumbs up and down under an answer (LUM-1047). Two toggles: tapping the active one clears
// the rating. The page owns the request; this is presentational.

import { ThumbsDown, ThumbsUp } from "lucide-react";

import { Button } from "../../components/ui/button";

export type Rating = "up" | "down" | null;

export interface RatingButtonsProps {
  value: Rating;
  busy: boolean;
  onChange(next: Rating): void;
}

export function RatingButtons({ value, busy, onChange }: RatingButtonsProps): JSX.Element {
  return (
    <>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        aria-label="Good answer"
        title="Good answer"
        aria-pressed={value === "up"}
        disabled={busy}
        onClick={() => onChange(value === "up" ? null : "up")}
      >
        <ThumbsUp aria-hidden="true" className={value === "up" ? "fill-current" : undefined} />
      </Button>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        aria-label="Bad answer"
        title="Bad answer"
        aria-pressed={value === "down"}
        disabled={busy}
        onClick={() => onChange(value === "down" ? null : "down")}
      >
        <ThumbsDown aria-hidden="true" className={value === "down" ? "fill-current" : undefined} />
      </Button>
    </>
  );
}
