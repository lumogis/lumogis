// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1082 — the type-scale arithmetic the e2e sweep reports with (tests/e2e/typeScale.ts).

import { describe, expect, it } from "vitest";

import {
  TYPE_SCALE_EXTRAS,
  offScaleLines,
  onScale,
  typeScalePx,
} from "../e2e/typeScale";

const has = (scale: number[], v: number) => scale.some((s) => Math.abs(s - v) < 1e-9);

describe("typeScalePx", () => {
  it("at the 15 px root holds the Tailwind steps and the two extras, and not 14 or 17", () => {
    const scale = typeScalePx(15);
    for (const v of [11.25, 13.125, 15, 16.875, 22.5, 12, 16]) expect(has(scale, v)).toBe(true);
    expect(has(scale, 14)).toBe(false);
    expect(has(scale, 17)).toBe(false);
  });

  it("follows the root: 0.8rem is 12.8 px at 16, and 12 appears once (text-xs only)", () => {
    const scale = typeScalePx(16);
    for (const v of [12, 14, 18, 24, 12.8, 16]) expect(has(scale, v)).toBe(true);
    expect(scale.filter((v) => Math.abs(v - 12) < 0.01)).toHaveLength(1);
  });
});

describe("onScale", () => {
  const scale = typeScalePx(15);

  it("rejects the 14.0625 px that a rem on body gave, and takes 13.125", () => {
    expect(onScale(14.0625, scale)).toBe(false);
    expect(onScale(13.125, scale)).toBe(true);
  });

  it("allows 0.1 px of rounding, not more", () => {
    expect(onScale(13.2, scale)).toBe(true); // 0.075 off
    expect(onScale(13.25, scale)).toBe(false); // 0.125 off
  });
});

describe("offScaleLines", () => {
  it("names only the sizes off the scale", () => {
    expect(offScaleLines([[17, "x"], [15, "y"], [11.25, "z"]], 15)).toEqual(['font-size 17px off the scale (e.g. "x")']);
  });
});

describe("TYPE_SCALE_EXTRAS", () => {
  it("every extra says why and is in exactly one unit", () => {
    for (const e of TYPE_SCALE_EXTRAS) {
      expect(e.why.trim()).not.toBe("");
      expect(["rem" in e, "px" in e].filter(Boolean)).toHaveLength(1);
    }
  });
});
