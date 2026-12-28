// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 (item 12, P4) — the current value on a Settings index row ("AI models ·
// Llama 3.2 · at home only", "Look and feel · System", "Email · 2 mailboxes"). Values come
// from data the client already reads: `me/shell`, the models list and the connected
// services list, through the SAME query keys and fetchers as the pages that own them
// (so the cache shape matches and no new request is made when they are cached). While an
// input loads or fails, the value is absent: no row ever says "Loading" or "undefined".

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { isAutoModel, MODELS_QUERY_KEY, type ModelsResponse } from "../../api/models";
import type { MeShellState } from "../../api/meShell";
import { useAuth } from "../../auth/AuthProvider";
import { getStoredTheme, type ThemeMode } from "../../design/theme";
import { countsAsConnectedService, ME_CONNECTORS_BASE } from "../me/MeConnectorsView";
import { isAddRow, SETTINGS, type SettingsEntry, type Viewer } from "./settingsNav";

/** The literal value of an Add row; never derived from the text of `addLabel`. */
export const ADD_ROW_VALUE = "Add";

export type RowValues = Partial<Record<string, string>>;

export interface RowValueInputs {
  /** `me/shell` flags; undefined while loading or failed. */
  shell?: MeShellState;
  models?: Pick<ModelsResponse, "models" | "default_model_id">;
  theme?: ThemeMode;
  /** How many connected services; undefined while loading or failed. */
  connections?: number;
  /** The row is shown as its Add row. */
  addRow?: boolean;
}

const THEME_LABEL: Record<ThemeMode, string> = { system: "System", light: "Light", dark: "Dark" };

/** One row's value, or undefined for "no value" (the purpose line shows instead). Pure. */
export function rowValueFor(slug: string, inputs: RowValueInputs): string | undefined {
  if (inputs.addRow) return ADD_ROW_VALUE;
  switch (slug) {
    case "models": {
      if (!inputs.shell || !inputs.models) return undefined;
      const id = inputs.models.default_model_id;
      const model = id ? inputs.models.models.find((m) => m.id === id) : undefined;
      if (!model) return "Not chosen yet";
      // LUM-878: Auto is neither at home nor online; it starts on this computer.
      if (isAutoModel(model)) return model.label;
      // The default model's own locality, then this person's privacy mode.
      const where = !model.is_local ? "online" : inputs.shell.online_ai_allowed ? "at home" : "at home only";
      return `${model.label} · ${where}`;
    }
    case "appearance":
      return inputs.theme ? THEME_LABEL[inputs.theme] : undefined;
    case "email": {
      const n = inputs.shell?.mailbox_count;
      if (typeof n !== "number" || n <= 0) return undefined;
      return n === 1 ? "1 mailbox" : `${n} mailboxes`;
    }
    case "connections": {
      const n = inputs.connections;
      if (typeof n !== "number") return undefined;
      return n === 0 ? "None yet · Add" : `${n} connected`;
    }
    default:
      return undefined;
  }
}

/** Values for every listed row of the index. */
export function useSettingsRowValues(viewer: Viewer, entries: readonly SettingsEntry[] = SETTINGS): RowValues {
  const { client } = useAuth();
  const models = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => client.getJson<ModelsResponse>("/api/v1/models"),
  });
  const connections = useQuery({
    queryKey: ["cc", "list", ME_CONNECTORS_BASE],
    queryFn: () => client.getJson<{ items: Array<{ connector: string }> }>(ME_CONNECTORS_BASE),
  });
  // theme.ts has no change event; the index remounts whenever you come back to it.
  const [theme] = useState<ThemeMode>(() => getStoredTheme());
  const shell = viewer.shell?.state === "ready" ? viewer.shell.flags : undefined;
  const inputs: RowValueInputs = {
    shell,
    models: models.data,
    theme,
    // Only the rows the Connected services page lists (mailboxes are Email's).
    connections: Array.isArray(connections.data?.items)
      ? connections.data.items.filter((i) => countsAsConnectedService(i.connector)).length
      : undefined,
  };
  const out: RowValues = {};
  for (const e of entries) {
    const value = rowValueFor(e.slug, { ...inputs, addRow: isAddRow(e, viewer) });
    if (value !== undefined) out[e.slug] = value;
  }
  return out;
}
