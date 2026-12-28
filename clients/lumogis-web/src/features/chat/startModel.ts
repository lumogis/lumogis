// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The one client rule for "which model does a new chat start with" (LUM-1061):
// the household default when this person can use it, else the first model they
// can use, else the first listed. The server sends the household default as a
// configured model; whether it is usable is per person (keys, privacy choice).

import { isAutoModel, type ModelDescriptor } from "../../api/models";

export function pickStartModel(
  models: ReadonlyArray<ModelDescriptor>,
  defaultId: string | null | undefined,
): string | undefined {
  if (defaultId) {
    const d = models.find((m) => m.id === defaultId);
    if (d?.enabled) return d.id;
  }
  return (models.find((m) => m.enabled) ?? models[0])?.id;
}

/**
 * Where a saved chat goes when its model is missing from the list: the household default
 * if it is a local model that is on, else the first local model that is on, else Auto.
 * Never an online model; `undefined` means stay.
 */
export function pickAfterMissingModel(
  models: ReadonlyArray<ModelDescriptor>,
  defaultId: string | null | undefined,
): string | undefined {
  const local = models.filter((m) => m.enabled && m.is_local && !isAutoModel(m));
  const chosen = local.find((m) => m.id === defaultId) ?? local[0];
  return (chosen ?? models.find((m) => m.enabled && isAutoModel(m)))?.id;
}
