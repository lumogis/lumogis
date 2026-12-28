// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The type scale as arithmetic (LUM-1082). Pure: no Playwright or axe import, because Vitest
// loads it (`tests/design/typeScale.test.ts`). The scale is Tailwind's rem steps times the
// page's live root font size, so a change of the root moves the scale with it; a hand-written
// px list broke each time the root changed.

/** Tailwind v4 text steps in rem: xs, sm, base, lg, xl, 2xl, 3xl, 4xl, 5xl. */
export const TAILWIND_REM_STEPS: readonly number[] = [0.75, 0.875, 1, 1.125, 1.25, 1.5, 1.875, 2.25, 3];

/**
 * Sizes that are deliberate and not a Tailwind step. A size defined in rem is listed in rem, so
 * it follows the root; only the iOS floor, which is a pixel rule, is in px.
 */
export const TYPE_SCALE_EXTRAS: readonly ({ rem: number; why: string } | { px: number; why: string })[] = [
  { rem: 0.8, why: "shadcn sm button and toggle (text-[0.8rem])" },
  { px: 16, why: "text boxes never under 16 px, or iOS zooms (LUM-1047, ui.css)" },
];

/** A computed size within this many px of a scale value counts as on the scale. */
export const TYPE_SCALE_TOLERANCE_PX = 0.1;

/** Every size on the scale at this root font size, in px, sorted, without duplicates. */
export function typeScalePx(rootPx: number): number[] {
  const sizes = [
    ...TAILWIND_REM_STEPS.map((s) => s * rootPx),
    ...TYPE_SCALE_EXTRAS.map((e) => ("rem" in e ? e.rem * rootPx : e.px)),
  ];
  return [...new Set(sizes)].sort((a, b) => a - b);
}

export function onScale(px: number, scale: readonly number[], tol = TYPE_SCALE_TOLERANCE_PX): boolean {
  return scale.some((s) => Math.abs(px - s) < tol);
}

/**
 * One line per computed size that is off the scale, with the first text that had it.
 * `text-[0.85em]` inline code in answers is relative on purpose and may be listed when an
 * answer with code is on screen.
 */
export function offScaleLines(sizes: ReadonlyArray<[number, string]>, rootPx: number): string[] {
  const scale = typeScalePx(rootPx);
  return sizes
    .filter(([px]) => !onScale(px, scale))
    .map(([px, sample]) => `font-size ${px}px off the scale (e.g. "${sample}")`);
}
