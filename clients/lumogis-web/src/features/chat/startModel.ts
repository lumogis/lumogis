// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The one client rule for "which model does a new chat start with" (LUM-1061):
// the household default when this person can use it, else the first model they
// can use, else the first listed. The server sends the household default as a
// configured model; whether it is usable is per person (keys, privacy choice).

import { AUTO_MODEL_ID, isAutoModel, type ModelDescriptor } from "../../api/models";

/** A leftover of the former small model is taken only as the household default. */
const mayTake = (m: ModelDescriptor, defaultId: string | null | undefined): boolean => !m.retired || m.id === defaultId;

/**
 * The household default when this person can use it, else the first usable model that is
 * local or Auto, else Auto, else the first local one. The page never picks an online model
 * by name itself: a named model gets everything, nothing is held back.
 */
export function pickStartModel(
  models: ReadonlyArray<ModelDescriptor>,
  defaultId: string | null | undefined,
): string | undefined {
  if (defaultId) {
    const d = models.find((m) => m.id === defaultId);
    if (d?.enabled) return d.id;
  }
  const usable = models.find((m) => m.enabled && (m.is_local || isAutoModel(m)) && mayTake(m, defaultId));
  const listedAuto = models.find((m) => m.id === AUTO_MODEL_ID && isAutoModel(m));
  return (usable ?? listedAuto ?? models.find((m) => m.is_local && mayTake(m, defaultId)))?.id;
}

/**
 * Where a saved chat goes when its model is missing or off: the household default if it is a
 * local model that is on, else the first local model that is on, else Auto, unless Auto would
 * answer online only. Never an online model; `undefined` means stay.
 */
export function pickAfterMissingModel(
  models: ReadonlyArray<ModelDescriptor>,
  defaultId: string | null | undefined,
  autoOnlineOnly = false,
): string | undefined {
  const local = models.filter((m) => m.enabled && m.is_local && !isAutoModel(m) && mayTake(m, defaultId));
  const chosen = local.find((m) => m.id === defaultId) ?? local[0];
  return (chosen ?? (autoOnlineOnly ? undefined : models.find((m) => m.enabled && isAutoModel(m))))?.id;
}
