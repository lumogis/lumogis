// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — one case per cell of the variant x state table in the plan (3 variants x 6
// states, admin and member for `failed`). The table is the oracle; this file is its copy.

import { describe, expect, it } from "vitest";

import type { ModelDownload } from "../../src/api/setup";
import {
  describeModelDownload,
  overallPercent,
  type ModelDownloadVariant,
} from "../../src/copy/modelDownload";

const item = (
  role: "search" | "chat",
  state: ModelDownload["items"][number]["state"],
  done: number | null = null,
  total: number | null = null,
) => ({ role, state, bytes_done: done, bytes_total: total });

const block = (m: Partial<ModelDownload> & Pick<ModelDownload, "state">): ModelDownload => ({
  items: [],
  seconds_left: null,
  reason: null,
  ...m,
});

function view(m: ModelDownload | null, variant: ModelDownloadVariant, isAdmin = true, announceReady = false) {
  return describeModelDownload(m, { variant, isAdmin, announceReady });
}

describe("describeModelDownload — variant × state", () => {
  describe("null (no block)", () => {
    it.each(["card", "banner", "line"] as const)("%s shows nothing", (v) => {
      expect(view(null, v).visible).toBe(false);
    });
  });

  describe("checking", () => {
    it("card says Getting ready… without a bar", () => {
      const v = view(block({ state: "checking" }), "card");
      expect(v).toMatchObject({ visible: true, title: "Getting ready…", showBar: false });
    });
    it("banner and line show nothing", () => {
      expect(view(block({ state: "checking" }), "banner").visible).toBe(false);
      expect(view(block({ state: "checking" }), "line").visible).toBe(false);
    });
  });

  describe("waiting_for_ollama", () => {
    const m = block({ state: "waiting_for_ollama" });
    it("card: title and line, no bar", () => {
      const v = view(m, "card");
      expect(v.title).toBe("Lumogis is getting its AI engine ready.");
      expect(v.lines).toEqual(["This usually takes under a minute."]);
      expect(v.showBar).toBe(false);
    });
    it("banner: title only", () => {
      const v = view(m, "banner");
      expect(v.title).toBe("Lumogis is getting its AI engine ready.");
      expect(v.lines).toEqual([]);
    });
    it("line: the title", () => {
      expect(view(m, "line").title).toBe("Lumogis is getting its AI engine ready.");
    });
  });

  describe("downloading", () => {
    const m = block({
      state: "downloading",
      seconds_left: 410,
      items: [item("search", "ready", 1024, 1024), item("chat", "downloading", 5 * 1024 * 1024, 20 * 1024 * 1024)],
    });
    it("card: title, item lines, bar, time line, create-now line", () => {
      const v = view(m, "card");
      expect(v.title).toBe("Lumogis is downloading its AI models");
      expect(v.lines).toEqual([
        "Search model: ready",
        "Chat model: 5.0 MB of 20 MB",
        "Chat will be ready in about 7 minutes.",
        "You can create the account now and look around while it finishes.",
      ]);
      expect(v.showBar).toBe(true);
      expect(v.percent).toBe(25);
    });
    it("banner: title, bar, time line", () => {
      const v = view(m, "banner");
      expect(v.title).toBe("Lumogis is downloading its AI models");
      expect(v.lines).toEqual(["Chat will be ready in about 7 minutes."]);
      expect(v.showBar).toBe(true);
    });
    it("line: the time, or 'still downloading' when unknown", () => {
      expect(view(m, "line").title).toBe("Chat will be ready in about 7 minutes.");
      expect(view({ ...m, seconds_left: null }, "line").title).toBe(
        "The chat model is still downloading.",
      );
    });
    it("45 s reads 'in about a minute'; unknown time shows the slow-connection line on the card", () => {
      expect(view({ ...m, seconds_left: 45 }, "banner").lines).toEqual([
        "Chat will be ready in about a minute.",
      ]);
      expect(view({ ...m, seconds_left: null }, "card").lines).toContain(
        "This can take a while on a slow connection.",
      );
    });
    it("a waiting chat model reads 'waits for the search model'", () => {
      const waiting = block({
        state: "downloading",
        items: [item("search", "downloading", 10, 100), item("chat", "waiting")],
      });
      expect(view(waiting, "card").lines).toContain("Chat model: waits for the search model");
    });
  });

  describe("ready", () => {
    const m = block({ state: "ready", items: [item("search", "ready"), item("chat", "ready")] });
    it("card and banner are hidden", () => {
      expect(view(m, "card").visible).toBe(false);
      expect(view(m, "banner").visible).toBe(false);
    });
    it("line: nothing in the chat region; 'Chat is ready.' on the Done step", () => {
      expect(view(m, "line").visible).toBe(false);
      expect(view(m, "line", true, true).title).toBe("Chat is ready.");
    });
    it("names only the roles present: 'Search is ready.' without a chat item", () => {
      const only = block({ state: "ready", items: [item("search", "ready")] });
      expect(view(only, "line", true, true).title).toBe("Search is ready.");
    });
  });

  describe("failed", () => {
    const other = block({ state: "failed", reason: "other" });
    const disk = block({ state: "failed", reason: "disk_full" });
    it("card always shows it (the person is the future admin), even for a non-admin", () => {
      const v = view(other, "card", false);
      expect(v).toMatchObject({
        visible: true,
        tone: "warning",
        title: "The AI model could not be downloaded",
        showHelpLink: true,
      });
      expect(v.lines).toEqual(["Lumogis tries again in a few minutes."]);
    });
    it("disk_full has its own copy", () => {
      const v = view(disk, "card");
      expect(v.title).toBe("There is not enough free disk space for the AI model");
      expect(v.lines[0]).toContain("Free some space");
    });
    it("banner: admins see it, members do not", () => {
      expect(view(other, "banner", true).visible).toBe(true);
      expect(view(other, "banner", false).visible).toBe(false);
    });
    it("line: admins see the title only, members nothing", () => {
      const v = view(other, "line", true);
      expect(v.visible).toBe(true);
      expect(v.lines).toEqual([]);
      expect(view(other, "line", false).visible).toBe(false);
    });
  });
});

describe("overallPercent", () => {
  it("is null while a model that is not ready has no known size", () => {
    expect(overallPercent([item("search", "ready", 100, 100), item("chat", "waiting")])).toBeNull();
  });
  it("never runs backwards when the chat model's size first appears", () => {
    const before = overallPercent([item("search", "downloading", 50, 100), item("chat", "waiting")]);
    const first = overallPercent([item("search", "ready", 100, 100), item("chat", "downloading", 0, 2000)]);
    const later = overallPercent([item("search", "ready", 100, 100), item("chat", "downloading", 1000, 2000)]);
    expect(before).toBeNull();
    expect(first).toBe(5); // 100 / 2100
    expect(later).not.toBeNull();
    expect(later as number).toBeGreaterThan(first as number);
  });
  it("sums several chat models into one bar", () => {
    expect(
      overallPercent([item("chat", "downloading", 50, 100), item("chat", "downloading", 50, 100)]),
    ).toBe(50);
  });
});
