// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Saving an automation to Home Assistant (ADR 454). Wire types are pinned against
// `orchestrator/models/house_automations.py` and `routes/api_v1/house_automations.py`.

import type { AutomationLines, HouseAutomation } from "./chat";
import type { ApiClient } from "./client";

export interface SaveAutomation {
  /** The card's id: a second press saves nothing twice. */
  id: string;
  automation: HouseAutomation;
  /** What the card showed. Core saves only while its own words are still these. */
  lines: AutomationLines;
}

export function saveAutomation(client: ApiClient, body: SaveAutomation): Promise<{ result: "saved" | "already" }> {
  return client.postJson("/api/v1/house/automations", body);
}
