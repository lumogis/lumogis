// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — the model download block of the public setup status. Anything that is not a
// valid block is null: an older Core, a skip-wait stack and a bad answer all read the same.

import { afterEach, describe, expect, it, vi } from "vitest";

import { getModelDownload, getNoLocalModel, parseModelDownload } from "../../src/api/setup";

const VALID = {
  state: "downloading",
  seconds_left: 410,
  reason: null,
  items: [
    { role: "search", state: "ready", bytes_done: 10, bytes_total: 10 },
    { role: "chat", state: "downloading", bytes_done: 5, bytes_total: 20 },
  ],
};

function respond(status: number, body: unknown): void {
  globalThis.fetch = vi.fn(async () =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }),
  ) as unknown as typeof fetch;
}

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("getModelDownload", () => {
  it("parses a valid block", async () => {
    respond(200, { needs_setup: true, models: VALID });
    const m = await getModelDownload();
    expect(m?.state).toBe("downloading");
    expect(m?.items).toHaveLength(2);
    expect(m?.seconds_left).toBe(410);
  });

  it("is null for a 404 (older Core)", async () => {
    respond(404, { detail: "Not Found" });
    expect(await getModelDownload()).toBeNull();
  });

  it("is null when the block is absent or null", async () => {
    respond(200, { needs_setup: false });
    expect(await getModelDownload()).toBeNull();
    respond(200, { needs_setup: false, models: null });
    expect(await getModelDownload()).toBeNull();
  });

  it("is null for a bad state, a bad role and negative bytes", async () => {
    respond(200, { models: { ...VALID, state: "exploding" } });
    expect(await getModelDownload()).toBeNull();
    respond(200, { models: { ...VALID, items: [{ role: "voice", state: "ready" }] } });
    expect(await getModelDownload()).toBeNull();
    respond(200, {
      models: { ...VALID, items: [{ role: "chat", state: "downloading", bytes_done: -1 }] },
    });
    expect(await getModelDownload()).toBeNull();
  });

  it("is null on a network error", async () => {
    globalThis.fetch = vi.fn(async () => {
      throw new TypeError("network down");
    }) as unknown as typeof fetch;
    expect(await getModelDownload()).toBeNull();
  });
});

describe("parseModelDownload", () => {
  it("keeps a failed block's reason and drops an unknown one", () => {
    expect(parseModelDownload({ state: "failed", items: [], reason: "disk_full" })?.reason).toBe(
      "disk_full",
    );
    expect(parseModelDownload({ state: "failed", items: [], reason: "mystery" })?.reason).toBeNull();
  });
});

describe("getNoLocalModel", () => {
  it("gives the reason only when the status names a known one", async () => {
    for (const reason of ["memory", "no_card", "ollama_elsewhere", "operator"]) {
      respond(200, { needs_setup: true, no_local_model: reason });
      expect(await getNoLocalModel()).toBe(reason);
    }
    for (const body of [{ needs_setup: true }, { no_local_model: null }, { no_local_model: "new_one" }]) {
      respond(200, body);
      expect(await getNoLocalModel()).toBeNull();
    }
    respond(503, { no_local_model: "no_card" });
    expect(await getNoLocalModel()).toBeNull();
  });
});
