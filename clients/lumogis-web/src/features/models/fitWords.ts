// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The fit badge's words (LUM-1061). The rule itself is the server's
// (`services/admin_ollama.py::model_fit`); this only names its three answers.

import type { ModelFit } from "../../api/adminOllama";

type BadgeVariant = "default" | "secondary" | "destructive" | "outline";

export const FIT_WORDS: Record<ModelFit, { text: string; variant: BadgeVariant }> = {
  fits: { text: "Fits", variant: "default" },
  tight: { text: "Tight", variant: "secondary" },
  too_big: { text: "Too big for this computer", variant: "destructive" },
};

/** The badge for a fit code, or `null` (no badge) when the server sent none. */
export function fitBadge(fit: ModelFit | null | undefined): { text: string; variant: BadgeVariant } | null {
  return fit ? (FIT_WORDS[fit] ?? null) : null;
}

/** Sizes and memory on the AI models page: decimal GB, one decimal ("2.0 GB"). */
export function formatGB(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes <= 0) return "—";
  return `${(bytes / 1e9).toFixed(1)} GB`;
}
