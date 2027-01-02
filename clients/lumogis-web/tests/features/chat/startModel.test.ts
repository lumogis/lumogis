// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1061: the one client rule for the model a new chat starts with.

import { describe, expect, it } from "vitest";

import type { ModelDescriptor } from "../../../src/api/models";
import { pickAfterMissingModel, pickStartModel } from "../../../src/features/chat/startModel";

function m(id: string, enabled: boolean): ModelDescriptor {
  return { id, label: id, is_local: true, enabled, provider: "ollama", accepts_images: false };
}

describe("pickStartModel", () => {
  it("starts on the household default when it is enabled", () => {
    expect(pickStartModel([m("a", true), m("b", true)], "b")).toBe("b");
  });

  it("skips a default this person cannot use (no key, own local-only choice)", () => {
    expect(pickStartModel([m("claude", false), m("llama", true)], "claude")).toBe("llama");
  });

  it("falls back to the first enabled model when the default is not listed", () => {
    expect(pickStartModel([m("a", false), m("b", true)], "gone")).toBe("b");
  });

  it("falls back to the first enabled model with no default", () => {
    expect(pickStartModel([m("a", false), m("b", true)], null)).toBe("b");
    expect(pickStartModel([m("a", false), m("b", true)], undefined)).toBe("b");
  });

  it("picks the first listed when none is enabled", () => {
    expect(pickStartModel([m("a", false), m("b", false)], "b")).toBe("a");
  });

  it("returns undefined for an empty list", () => {
    expect(pickStartModel([], "a")).toBeUndefined();
  });
});

describe("pickAfterMissingModel", () => {
  const online = (id: string, enabled = true): ModelDescriptor => ({ ...m(id, enabled), is_local: false });
  const auto = (enabled: boolean): ModelDescriptor => ({ ...m("auto", enabled), provider: "lumogis" });

  it("takes the household default when it is a local model that is on", () => {
    expect(pickAfterMissingModel([m("a", true), m("b", true)], "b")).toBe("b");
  });

  it("takes the first local model that is on when the default is online, off or missing", () => {
    const models = [online("claude"), m("off", false), m("a", true)];
    for (const def of ["claude", "off", "gone", null, undefined]) {
      expect(pickAfterMissingModel(models, def)).toBe("a");
    }
  });

  it("takes Auto when no local model is on, even if Auto is listed as local", () => {
    expect(pickAfterMissingModel([auto(true), m("a", false), online("claude")], "claude")).toBe("auto");
    expect(pickAfterMissingModel([auto(true), m("a", true)], "auto")).toBe("a");
  });

  it("never takes an online model", () => {
    expect(pickAfterMissingModel([online("claude"), auto(false), m("a", false)], "claude")).toBeUndefined();
  });
});

describe("the page never picks an online model by name (LUM-1224)", () => {
  const online = (id: string): ModelDescriptor => ({ ...m(id, true), is_local: false });
  const auto = (enabled: boolean): ModelDescriptor => ({ ...m("auto", enabled), is_local: false, provider: "lumogis" });

  it("takes Auto that is off before an online model that is on", () => {
    expect(pickStartModel([auto(false), online("claude")], null)).toBe("auto");
  });

  it("takes a local model that is on before Auto that is off", () => {
    expect(pickStartModel([auto(false), online("claude"), m("a", true)], null)).toBe("a");
  });

  it("takes nothing when only online models are listed", () => {
    expect(pickStartModel([online("claude")], null)).toBeUndefined();
  });

  it("still takes the household default, which a person chose", () => {
    expect(pickStartModel([auto(false), online("claude")], "claude")).toBe("claude");
  });

  it("does not take Auto for a saved chat when Auto answers online only", () => {
    expect(pickAfterMissingModel([auto(true), online("claude")], null, true)).toBeUndefined();
    expect(pickAfterMissingModel([auto(true), m("a", true)], null, true)).toBe("a");
  });
});

describe("a downloaded copy of the former small model (LUM-1224)", () => {
  const old = { ...m("llama3.2", true), retired: true };
  const online = { ...m("claude", true), is_local: false };
  const auto = (enabled: boolean): ModelDescriptor => ({ ...m("auto", enabled), provider: "lumogis" });

  it("is never taken for a new chat", () => {
    expect(pickStartModel([auto(false), old, online], null)).toBe("auto");
    expect(pickStartModel([old], null)).toBeUndefined();
    expect(pickStartModel([old, m("qwen", true)], null)).toBe("qwen");
  });

  it("is never where a chat moves to", () => {
    expect(pickAfterMissingModel([auto(true), old], null)).toBe("auto");
    expect(pickAfterMissingModel([auto(true), old], null, true)).toBeUndefined();
  });

  it("is used when the household made it its default", () => {
    expect(pickStartModel([auto(false), old], "llama3.2")).toBe("llama3.2");
    expect(pickAfterMissingModel([auto(true), old], "llama3.2")).toBe("llama3.2");
  });
});
