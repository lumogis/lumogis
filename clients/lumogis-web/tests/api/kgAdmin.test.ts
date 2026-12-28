// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-960 — the client for Core's root knowledge graph admin routes.
import { describe, expect, it, vi } from "vitest";

import type { ApiClient } from "../../src/api/client";
import {
  addStopPhrase,
  decideReviewItem,
  fetchKgJobStatus,
  fetchKgSettings,
  fetchReviewQueue,
  fetchStopPhrases,
  removeStopPhrase,
  resetKgSetting,
  runWeeklyCheck,
  saveKgSetting,
} from "../../src/api/kgAdmin";

function fake() {
  const getJson = vi.fn().mockResolvedValue({ settings: [{ key: "k" }] });
  const postJson = vi.fn().mockResolvedValue({});
  const del = vi.fn().mockResolvedValue({});
  const client = { getJson, postJson, delete: del } as unknown as ApiClient;
  return { client, getJson, postJson, del };
}

describe("kgAdmin client", () => {
  it("fetchKgSettings reads GET /kg/settings and returns .settings", async () => {
    const { client, getJson } = fake();
    const rows = await fetchKgSettings(client);
    expect(getJson.mock.calls[0]![0]).toBe("/kg/settings");
    expect(rows).toEqual([{ key: "k" }]);
  });

  it("saveKgSetting posts exactly the settings envelope", async () => {
    const { client, postJson } = fake();
    await saveKgSetting(client, "entity_quality_lower", "0.4");
    expect(postJson).toHaveBeenCalledWith("/kg/settings", {
      settings: [{ key: "entity_quality_lower", value: "0.4" }],
    });
  });

  it("resetKgSetting encodes the key in the DELETE path", async () => {
    const { client, del } = fake();
    await resetKgSetting(client, "a/b");
    expect(del).toHaveBeenCalledWith("/kg/settings/a%2Fb");
  });

  it("decideReviewItem sends item_type, item_id and action, and no user_id", async () => {
    const { client, postJson } = fake();
    await decideReviewItem(client, "staged_entity", "e1", "promote");
    expect(postJson).toHaveBeenCalledWith("/review-queue/decide", {
      item_type: "staged_entity",
      item_id: "e1",
      action: "promote",
    });
    const body = postJson.mock.calls[0]![1] as Record<string, unknown>;
    expect(Object.keys(body)).not.toContain("user_id");
  });

  it("fetchReviewQueue asks for every source", async () => {
    const { client, getJson } = fake();
    await fetchReviewQueue(client);
    expect(getJson.mock.calls[0]![0]).toBe("/review-queue?source=all");
  });

  it("add and remove stop phrases post the action and phrase", async () => {
    const { client, postJson } = fake();
    await addStopPhrase(client, "x y");
    await removeStopPhrase(client, "x y");
    expect(postJson).toHaveBeenNthCalledWith(1, "/kg/stop-entities", { action: "add", phrase: "x y" });
    expect(postJson).toHaveBeenNthCalledWith(2, "/kg/stop-entities", { action: "remove", phrase: "x y" });
  });

  it("the read calls and the weekly trigger use their routes", async () => {
    const { client, getJson, postJson } = fake();
    await fetchKgJobStatus(client);
    await fetchStopPhrases(client);
    await runWeeklyCheck(client);
    expect(getJson.mock.calls.map((c) => c[0])).toEqual(["/kg/job-status", "/kg/stop-entities"]);
    expect(postJson).toHaveBeenCalledWith("/kg/trigger-weekly", {});
  });
});
