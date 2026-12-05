// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The one page-level overflow check for every Playwright spec (LUM-1016).
//
// It measures `body` AND `#lumogis-main`. Inside the app shell `.lumogis-shell` clips
// horizontal overflow (`overflow-x: clip`) and `#lumogis-main` scrolls (`overflow: auto`),
// so wide content never widens `document.documentElement`: a check on `documentElement`
// cannot fail for a page in the shell (LUM-993 Pass 2a). The scroll container is where
// overflow shows up.
import { expect, type Page } from "@playwright/test";

/** Pixels by which the page, or the shell's scroll container, is wider than it is shown. */
export async function pageOverflowPx(page: Page): Promise<number> {
  return page.evaluate(() => {
    const main = document.getElementById("lumogis-main");
    return Math.max(
      document.body.scrollWidth - document.body.clientWidth,
      main ? main.scrollWidth - main.clientWidth : 0,
    );
  });
}

export async function expectNoPageHorizontalOverflow(page: Page): Promise<void> {
  const over = await pageOverflowPx(page);
  expect(over, `the page is ${over}px wider than the screen`).toBeLessThanOrEqual(1);
}
