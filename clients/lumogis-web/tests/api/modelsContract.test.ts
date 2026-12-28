// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * LUM-881 — the hand-written `ModelDisabledReason` list must equal the enum the
 * server publishes, so the Web cannot drift from `orchestrator/models/api_v1.py`.
 *
 * LUM-1017 (W11) — `accepts_images`: the capability flag the chat page reads to say a
 * model cannot see photos. The snapshot is regenerated from Core (`make openapi-check`),
 * so this test passes only once the snapshot carries the field.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { MODEL_DISABLED_REASONS, type ModelDescriptor } from "../../src/api/models";

interface Schema {
  anyOf?: { enum?: string[]; type?: string }[];
}

describe("ModelDescriptor.disabled_reason contract", () => {
  it("TS vocabulary equals the OpenAPI snapshot enum", () => {
    const snapshot = JSON.parse(readFileSync(resolve(__dirname, "../../openapi.snapshot.json"), "utf8")) as {
      components: { schemas: Record<string, { properties: Record<string, Schema>; required?: string[] }> };
    };
    const descriptor = snapshot.components.schemas.ModelDescriptor;
    const prop = descriptor.properties.disabled_reason;
    expect(prop, "snapshot lacks ModelDescriptor.disabled_reason").toBeTruthy();
    const members = (prop.anyOf ?? []).filter((m) => Array.isArray(m.enum));
    expect(members).toHaveLength(1);
    expect(new Set(members[0].enum)).toEqual(new Set(MODEL_DISABLED_REASONS));
    expect(descriptor.required ?? []).not.toContain("disabled_reason");
  });
});

describe("ModelDescriptor.accepts_images contract (LUM-1017)", () => {
  it("the snapshot publishes accepts_images as a boolean, and the type carries it", () => {
    const snapshot = JSON.parse(readFileSync(resolve(__dirname, "../../openapi.snapshot.json"), "utf8")) as {
      components: { schemas: Record<string, { properties: Record<string, { type?: string }> }> };
    };
    const prop = snapshot.components.schemas.ModelDescriptor.properties.accepts_images;
    expect(prop, "snapshot lacks ModelDescriptor.accepts_images").toBeTruthy();
    expect(prop.type).toBe("boolean");
    // Compile-time: the hand-written type has the same field.
    const sample: ModelDescriptor["accepts_images"] = true;
    expect(typeof sample).toBe("boolean");
  });
});

describe("ModelDescriptor.subscription contract (LUM-1047)", () => {
  it("the snapshot publishes subscription as a boolean defaulting to false, and the type carries it", () => {
    const snapshot = JSON.parse(readFileSync(resolve(__dirname, "../../openapi.snapshot.json"), "utf8")) as {
      components: {
        schemas: Record<string, { properties: Record<string, { type?: string; default?: unknown }>; required?: string[] }>;
      };
    };
    const descriptor = snapshot.components.schemas.ModelDescriptor;
    const prop = descriptor.properties.subscription;
    expect(prop, "snapshot lacks ModelDescriptor.subscription").toBeTruthy();
    expect(prop.type).toBe("boolean");
    expect(prop.default).toBe(false);
    // Optional: an older server omits it.
    expect(descriptor.required ?? []).not.toContain("subscription");
    // Compile-time: the hand-written type has the same field.
    const sample: ModelDescriptor["subscription"] = true;
    expect(typeof sample).toBe("boolean");
  });
});
