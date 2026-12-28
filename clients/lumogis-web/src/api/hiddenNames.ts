// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import type { ApiClient } from "./client";

/** The household's names to hide before a question goes online: one person per line, nicknames after commas. */
export interface HiddenNames {
  names: string[];
}

export async function fetchHiddenNames(client: ApiClient): Promise<HiddenNames> {
  return client.getJson<HiddenNames>("/api/v1/hidden-names");
}

export async function putHiddenNames(client: ApiClient, names: string[]): Promise<HiddenNames> {
  return client.putJson<HiddenNames, HiddenNames>("/api/v1/hidden-names", { names });
}
