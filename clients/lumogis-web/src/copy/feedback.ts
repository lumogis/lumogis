// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One success wording after a save (LUM-1016). The only module that imports
// `toast` from sonner, apart from components/ui/sonner.tsx and RouteFlash.tsx;
// tests/design/vocabulary.test.ts keeps it that way. Every success uses
// toast.success so every save gets the same icon.

import { toast } from "sonner";

import type { DescribedError } from "@/copy/errors";

function capitalise(s: string): string {
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : s;
}

/** "Saved." or "{What} saved." */
export function notifySaved(what?: string): void {
  toast.success(what ? `${capitalise(what)} saved.` : "Saved.");
}

/** "{What} removed." */
export function notifyRemoved(what: string): void {
  toast.success(`${capitalise(what)} removed.`);
}

/** Bespoke success text ("Test message sent. …", "Key revoked."). */
export function notifyDone(message: string): void {
  toast.success(message);
}

/** A neutral notice that is not a success (a refusal, a redirect). No check icon. */
export function notifyInfo(message: string): void {
  toast(message);
}

/** A row action with no form to show an inline error beside. */
export function notifyError(described: DescribedError): void {
  toast.error(described.message);
}
