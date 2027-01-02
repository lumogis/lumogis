// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The one tab of a run. Every page opening, every read and every write goes through here, so the
// locks are in one place: only the allowed site, calm pace, daily limit, and the run ends when the
// member takes the tab somewhere else.

import { isPageState, stopSign } from "./check";
import { fill, type FillKind, type FillResult } from "./page/fill";
import { read, type ReadKind } from "./page/read";
import { scroll } from "./page/scroll";
import { bareHost, recipeFor, siteHosts } from "./sites";

export const DAY_LIMIT = 100;
export const LOAD_LIMIT_MS = 30_000;

export type Ending =
  | "done" | "stopped" | "sign_in" | "robot_check" | "blocked" | "left_site" | "left_page" | "tab_closed"
  | "no_search_field" | "no_offers" | "day_limit" | "not_loaded" | "home_unreachable" | "disconnected"
  | "model_unavailable" | "no_home_model" | "mismatch" | "busy";

export class End extends Error {
  constructor(readonly ending: Ending) {
    super(ending);
  }
}

/** The page did not finish loading in time. */
export class Slow extends Error {}

export type TabInfo = { url?: string; status?: string };

export type TabDeps = {
  tabs: {
    open: () => Promise<number>;
    /** Resolves when the page at that address has finished loading. */
    go: (tabId: number, address: string) => Promise<void>;
    get: (tabId: number) => Promise<TabInfo | null>;
    show: (tabId: number) => Promise<unknown>;
  };
  scripting: { run: (tabId: number, func: (...args: never[]) => unknown, args: unknown[]) => Promise<unknown> };
  counter: { count: (host: string) => Promise<number>; add: (host: string) => Promise<void> };
  now: () => number;
  sleep: (ms: number) => Promise<void>;
  pauseMs: number;
};

const trimmed = (path: string): string => path.replace(/\/+$/, "");
const longNumber = (path: string): string | undefined => path.match(/\d{5,}/g)?.at(-1);

/** Pages rewrite their own path: a slash at the end, or a title before the offer's number. */
export function sameOffer(a: string, b: string): boolean {
  const id = longNumber(a);
  return trimmed(a) === trimmed(b) || (id !== undefined && id === longNumber(b));
}

export function browserTab(deps: TabDeps, site: string, signal: AbortSignal) {
  // Until the first page is there, the site may answer with or without "www.".
  let host = site;
  let hosts = siteHosts(site);
  const countedAs = hosts.length > 1 ? bareHost(site) : site;
  let tabId = -1;
  let lastOpening = -Infinity;
  // Paths the tab may show while no opening of the run is under way; null until the first one.
  let paths: string[] | null = null;
  // The results page may be gone back to at any time.
  let resultsPath: string | null = null;

  const stopped = new Promise<never>((_, reject) => {
    if (signal.aborted) reject(new End("stopped"));
    signal.addEventListener("abort", () => reject(new End("stopped")), { once: true });
  });
  stopped.catch(() => {});
  /** Every wait of the run goes through here, so Stop works during any of them. */
  const orStop = <T>(work: Promise<T>): Promise<T> => {
    work.catch(() => {});
    return Promise.race([stopped, work]);
  };
  const sleep = (ms: number): Promise<void> => orStop(deps.sleep(ms));

  /** The tab's address, only if it is still on the allowed site. */
  async function address(): Promise<URL & { loaded: boolean }> {
    if (signal.aborted) throw new End("stopped");
    const tab = await orStop(deps.tabs.get(tabId));
    if (!tab) throw new End("tab_closed");
    // Chrome gives no address for a site without permission: the same as another site.
    const url = tab.url ? new URL(tab.url) : null;
    if (!url || url.protocol !== "https:" || !hosts.includes(url.host)) throw new End("left_site");
    return Object.assign(url, { loaded: tab.status === "complete" });
  }

  async function stillThere(): Promise<void> {
    const url = await address();
    if (paths && url.pathname !== resultsPath && !paths.some((p) => sameOffer(p, url.pathname))) throw new End("left_page");
  }

  async function script(func: (...args: never[]) => unknown, args: unknown[]): Promise<unknown> {
    try {
      return await orStop(deps.scripting.run(tabId, func, args));
    } catch (error) {
      const text = String((error as Error)?.message ?? error);
      // Chrome's own error page stands where the site refused to answer: a block.
      if (/error page/i.test(text)) throw new End("blocked");
      if (/no tab with id/i.test(text)) throw new End("tab_closed");
      if (/cannot access|permission/i.test(text)) throw new End("left_site");
      throw error;
    }
  }

  /** Looks at the page as it is now and ends the run on a sign-in page, a check or a block. */
  async function inspect(): Promise<number> {
    const url = await address();
    const state = await script(read, ["state", null, hosts]);
    if (!isPageState(state)) throw new End("blocked");
    const at = new URL(state.address);
    if (at.protocol !== "https:" || !hosts.includes(at.host)) throw new End("left_site");
    const sign = stopSign(state, url.pathname);
    if (sign) throw new End(sign);
    return state.status;
  }

  /** Waits out the pause between two openings and checks the day's limit. */
  async function beforeOpening(): Promise<void> {
    if ((await orStop(deps.counter.count(countedAs))) >= DAY_LIMIT) throw new End("day_limit");
    const wait = lastOpening + deps.pauseMs - deps.now();
    if (wait > 0) await sleep(wait);
    if (tabId >= 0) await stillThere();
  }

  async function countOpening(): Promise<void> {
    lastOpening = deps.now();
    paths = null;
    await deps.counter.add(countedAs);
  }

  return {
    /** The host the run is on, fixed by its first page. */
    host: (): string => host,
    countedAs,
    /** Whether the offer's address led to a list, the front page or another page than the offer's. */
    async wentElsewhere(target: string): Promise<boolean> {
      const from = new URL(target).pathname;
      const to = (await address()).pathname;
      const pattern = recipeFor(host)?.offerPath;
      if (pattern && !pattern.test(to)) return true;
      if (sameOffer(from, to)) return false;
      const id = longNumber(from);
      const last = from.split("/").filter(Boolean).at(-1) ?? "";
      return to === "/" || to === resultsPath || !(id ? to.includes(id) : to.split("/").includes(last));
    },
    orStop,
    sleep,
    address,
    inspect,
    beforeOpening,
    countOpening,
    /** The page the run is now on; anywhere else means the member went away. */
    async settleHere(): Promise<void> {
      paths = [(await address()).pathname];
    },
    /** The run is still waiting for its own page: its path may change. */
    waitingForPage(): void {
      paths = null;
    },
    async keepAsResults(): Promise<void> {
      resultsPath = (await address()).pathname;
    },
    /** Opens an address the code made or checked. Returns the response status. */
    async open(target: string): Promise<number> {
      await beforeOpening();
      if (tabId < 0) tabId = await orStop(deps.tabs.open());
      const previous = paths ?? [];
      await countOpening();
      const late = sleep(LOAD_LIMIT_MS).then(() => {
        throw new Slow();
      });
      try {
        await Promise.race([orStop(deps.tabs.go(tabId, target)), late]);
      } catch (error) {
        if (error instanceof Slow) paths = [...previous, new URL(target).pathname];
        if (/no tab with id/i.test(String((error as Error)?.message))) throw new End("tab_closed");
        throw error;
      }
      const status = await inspect();
      await this.settleHere();
      host = (await address()).host;
      hosts = [host];
      return status;
    },
    async read(kind: ReadKind, pattern: string | null): Promise<unknown> {
      await stillThere();
      return script(read, [kind, pattern, hosts]);
    },
    async fill(kind: FillKind, value: string): Promise<FillResult | "lost"> {
      await stillThere();
      let result: FillResult;
      try {
        result = (await script(fill, [kind, value, host])) as FillResult;
      } catch (error) {
        if (error instanceof End) throw error;
        // The page left before the script could answer: the form was sent.
        return "lost";
      }
      if (result === "left_site") throw new End("left_site");
      return result;
    },
    async scroll(): Promise<void> {
      await stillThere();
      await script(scroll, [host]);
    },
    show: (): Promise<unknown> => (tabId >= 0 ? deps.tabs.show(tabId).catch(() => {}) : Promise.resolve()),
  };
}

export type RunTab = ReturnType<typeof browserTab>;
