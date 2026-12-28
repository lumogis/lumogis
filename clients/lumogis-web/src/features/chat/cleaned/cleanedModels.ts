// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Online models a member may only ask with names and numbers hidden (LUM-1127): Core lists them
// in `cleaned_models` while the catalog has them switched off for this member.

import type { ModelDescriptor } from "../../../api/models";

export interface PickerModel extends ModelDescriptor {
  /** Every question to it is shown to the member first. It must never be asked directly. */
  cleaned?: boolean;
}

export function withCleanedModels(models: readonly ModelDescriptor[], cleanedIds: readonly string[]): PickerModel[] {
  return models.map((m) =>
    !m.enabled && !m.is_local && cleanedIds.includes(m.id)
      ? { ...m, enabled: true, disabled_reason: null, cleaned: true }
      : m,
  );
}
