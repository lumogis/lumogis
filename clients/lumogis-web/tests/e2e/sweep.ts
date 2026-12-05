// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The page sweep helpers (LUM-1016, LUM-1047; moved here by LUM-1048 so the 390 px admin
// sweep, the 1440 px sweep and the member sweep share them). `visit` loads a page and lists
// its problems: h1, sideways overflow, 16 px text boxes, the fixed shell (touch only), axe,
// and (optionally) the glossary's banned words.

import { expect, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

import { bannedWords } from "../../src/copy/glossary";
import { pageOverflowPx } from "./layout";
import { LONG_TOKEN } from "./phoneFixtures";

export interface Visit {
  url: string;
  /** The h1 the page must show, when known (Settings pages). */
  title?: string;
  /** Check the rendered text for the glossary's banned words. */
  words?: "member" | "admin";
  /** Wait for the mocked long name to render before measuring (the h1 shows before the data). */
  data?: boolean;
  /** Open this tab first: the data is not on the page's first tab (Capture opens on Compose). */
  tab?: string;
  /** LUM-1048: type this into "Search query", press Enter and wait for the mocked results. */
  search?: string;
}

/**
 * LUM-1047: iOS Safari zooms the page when a text box under 16 px takes focus. Every visible
 * text box, text area and select on the page must compute to at least 16 px (the unlayered rule
 * at the end of ui.css), on a touch screen and in a narrow desktop window alike.
 */
export async function smallTextBoxes(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const skip = new Set(["checkbox", "radio", "range", "file", "color", "button", "submit", "reset", "hidden"]);
    const out: string[] = [];
    for (const el of Array.from(document.querySelectorAll<HTMLElement>("input, textarea, select"))) {
      if (el instanceof HTMLInputElement && skip.has(el.type)) continue;
      const box = el.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) continue;
      const size = parseFloat(getComputedStyle(el).fontSize);
      if (size < 16) {
        const name = el.getAttribute("aria-label") ?? el.id ?? el.tagName.toLowerCase();
        out.push(`text box "${name}" computes ${size}px (iOS zooms the page under 16px)`);
      }
    }
    return out;
  });
}

/**
 * LUM-1047: the shell is fixed and fills the screen, and `#lumogis-main` (not the document)
 * does the scrolling without moving the shell. The two document-level checks of LUM-1016 could
 * not fail with a fixed shell, so they are replaced by these.
 */
export async function shellProblems(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const out: string[] = [];
    const shell = document.querySelector<HTMLElement>(".lumogis-shell");
    if (shell === null) return ["there is no .lumogis-shell"];
    if (getComputedStyle(shell).position !== "fixed") out.push("the shell is not position: fixed");
    const r = shell.getBoundingClientRect();
    if (Math.abs(r.top) > 1) out.push(`the shell starts ${r.top}px down the screen`);
    if (Math.abs(r.height - innerHeight) > 1) out.push(`the shell is ${r.height}px tall on a ${innerHeight}px screen`);
    const main = document.getElementById("lumogis-main");
    if (main !== null) {
      if (main.scrollWidth > main.clientWidth + 1) out.push("#lumogis-main scrolls sideways");
      if (main.scrollHeight > main.clientHeight + 1) {
        main.scrollTop = 200;
        if (main.scrollTop <= 0) out.push("#lumogis-main does not scroll");
        if (Math.abs(shell.getBoundingClientRect().top - r.top) > 1) out.push("scrolling #lumogis-main moved the shell");
        main.scrollTop = 0;
      }
    }
    return out;
  });
}

export async function visit(page: Page, v: Visit, touch = true): Promise<string[]> {
  const problems: string[] = [];
  const at = (msg: string): void => void problems.push(`${v.url}: ${msg}`);
  await page.goto(v.url);
  const h1 = page.locator("#lumogis-main h1").first();
  try {
    await expect(h1).toBeVisible({ timeout: 20_000 });
  } catch {
    at("no h1 became visible (blank page, 404 or redirect)");
    return problems;
  }
  if (v.tab !== undefined) await page.getByRole("tab", { name: v.tab, exact: true }).click();
  if (v.search !== undefined) {
    const box = page.getByRole("searchbox", { name: "Search query" }).or(page.getByRole("textbox", { name: "Search query" }));
    await box.first().fill(v.search);
    await box.first().press("Enter");
    try {
      await expect(page.locator("#lumogis-main").getByText(LONG_TOKEN).first()).toBeVisible({ timeout: 20_000 });
    } catch {
      at("the mocked search results did not render, so the results layout was not tested");
      return problems;
    }
  }
  if (v.data) {
    try {
      await expect(page.locator("#lumogis-main").getByText(LONG_TOKEN).first()).toBeVisible({ timeout: 20_000 });
    } catch {
      at("the long-name data did not render, so the layout was not tested");
      return problems;
    }
  }
  const want = new URL(v.url, "http://x");
  const got = new URL(page.url());
  if (!got.pathname.startsWith(want.pathname)) at(`landed on ${got.pathname} instead`);
  if (v.title !== undefined) {
    const text = (await h1.innerText()).trim();
    if (text !== v.title) at(`h1 is "${text}", expected "${v.title}"`);
  }
  const over = await pageOverflowPx(page);
  if (over > 1) at(`the page is ${over}px wider than the screen`);
  // The 16 px rule (ui.css) applies to touch screens and windows under 720 px; a wide
  // desktop window keeps its sizes on purpose, so the 1440 sweeps do not check it.
  if (touch || (page.viewportSize()?.width ?? 0) < 720) for (const line of await smallTextBoxes(page)) at(line);
  if (touch) for (const line of await shellProblems(page)) at(line);

  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  for (const x of axe.violations) at(`axe ${x.id} (${x.impact}): ${x.nodes.length} node(s)`);
  const heading = await new AxeBuilder({ page }).withRules(["page-has-heading-one"]).analyze();
  for (const x of heading.violations) at(`axe ${x.id}: the page has no h1`);

  if (v.words) {
    const text = await page.locator("#lumogis-main").innerText();
    for (const w of bannedWords()) {
      if (w.audience === "members" && v.words === "admin") continue;
      const m = text.match(w.re);
      if (m) at(`says "${m[0]}" (say ${w.say})`);
    }
  }
  return problems;
}

export async function sweep(page: Page, visits: Visit[], touch = true): Promise<void> {
  const problems: string[] = [];
  for (const v of visits) problems.push(...(await visit(page, v, touch)));
  expect(problems, problems.join("\n")).toEqual([]);
}

/**
 * LUM-1048 (checklist item 4) — every button, tab, menu item and link matched by `selector`
 * that is visible must be at least 44 × 44 px. ASSERTED only on the closed list of surfaces
 * LUM-1048 builds (`TOUCH_TARGET_ASSERTED`); elsewhere it is REPORTED.
 *
 * Ratchet (LUM-1048 follow-up, in-code outcome): once the reported findings on the other
 * pages are fixed, move their selectors from `TOUCH_TARGET_REPORTED` into the asserted list.
 */
export const TOUCH_TARGET_ASSERTED = [
  ".lumogis-shell__bottom a",
  ".lumogis-shell__bottom button",
  "[data-testid=sidebar-chats] button",
  "[role=dialog] button",
  "[role=alertdialog] button",
  "[data-testid=settings-home] a",
  "[data-testid=settings-home] button",
].join(", ");
export const TOUCH_TARGET_REPORTED = "#lumogis-main a, #lumogis-main button";

export async function touchTargetProblems(page: Page, selector: string): Promise<string[]> {
  return page.evaluate((sel) => {
    const out: string[] = [];
    for (const el of Array.from(document.querySelectorAll<HTMLElement>(sel))) {
      const box = el.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) continue;
      const style = getComputedStyle(el);
      if (style.visibility === "hidden" || style.display === "none") continue;
      if (el.closest("[aria-hidden=true]") !== null) continue;
      if (box.width < 43.5 || box.height < 43.5) {
        const name = (el.getAttribute("aria-label") ?? el.textContent ?? el.tagName).trim().slice(0, 40);
        out.push(`"${name}" is ${Math.round(box.width)}×${Math.round(box.height)}px (under 44×44)`);
      }
    }
    return out;
  }, selector);
}

/** The type scale's sizes in px (12, 13, 14, 15, 16, 18, 20, 24, 30, 36). Reported, not asserted. */
export const TYPE_SCALE_PX = [12, 13, 14, 15, 16, 18, 20, 24, 30, 36];

export async function typeScaleReport(page: Page): Promise<string[]> {
  return page.evaluate((scale) => {
    const sizes = new Map<number, string>();
    const main = document.getElementById("lumogis-main");
    if (main === null) return [];
    const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n !== null; n = walker.nextNode()) {
      const el = n.parentElement;
      if (el === null || (n.textContent ?? "").trim() === "") continue;
      const box = el.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) continue;
      const px = Math.round(parseFloat(getComputedStyle(el).fontSize) * 10) / 10;
      if (!scale.includes(Math.round(px)) && !sizes.has(px)) sizes.set(px, (n.textContent ?? "").trim().slice(0, 30));
    }
    return [...sizes.entries()].map(([px, text]) => `font-size ${px}px off the scale (e.g. "${text}")`);
  }, TYPE_SCALE_PX);
}
