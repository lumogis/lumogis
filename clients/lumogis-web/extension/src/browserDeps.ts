// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// What a run uses in a real browser.

import type { Connection } from "./connection";
import { homeFor } from "./home";
import type { RunDeps } from "./run";
import { recipeFor, siteHosts } from "./sites";

const PAUSE_MS = import.meta.env.MODE === "e2e" ? 200 : 5000;

function go(tabId: number, address: string): Promise<void> {
  return new Promise((resolve, reject) => {
    let loading = false;
    const finish = (error?: unknown): void => {
      chrome.tabs.onUpdated.removeListener(updated);
      chrome.tabs.onRemoved.removeListener(removed);
      if (error) reject(error);
      else resolve();
    };
    const updated = (id: number, change: { status?: string }): void => {
      if (id !== tabId) return;
      if (change.status === "loading") loading = true;
      else if (change.status === "complete" && loading) finish();
    };
    const removed = (id: number): void => {
      if (id === tabId) finish(new Error(`No tab with id: ${tabId}.`));
    };
    chrome.tabs.onUpdated.addListener(updated);
    chrome.tabs.onRemoved.addListener(removed);
    chrome.tabs.update(tabId, { url: address }).catch(finish);
  });
}

type Opened = { date: string } & Record<string, number | string>;

const today = (): string => new Date().toLocaleDateString("en-CA");

async function opened(): Promise<Opened> {
  const stored = (await chrome.storage.local.get("opened")).opened as Opened | undefined;
  return stored?.date === today() ? stored : { date: today() };
}

/** The tab of the window a search from chat opened; kept until its run ends. */
type OwnTab = { id: number; host: string };

async function ownTab(): Promise<OwnTab | null> {
  return ((await chrome.storage.session.get("ownTab")).ownTab as OwnTab | undefined) ?? null;
}

/** A window of its own that doesn't take the focus. */
async function openWindow(host: string): Promise<number> {
  const id = (await chrome.windows.create({ url: "about:blank", focused: false }))!.tabs![0]!.id!;
  await chrome.storage.session.set({ ownTab: { id, host } });
  return id;
}

/**
 * Whether the tab still shows a page of a run on `host`: an offer, the search, nothing yet, or the
 * start page where a run without a search address types.
 */
function showsRunPage(address: string, host: string): boolean {
  if (address === "about:blank") return true;
  const url = new URL(address);
  const recipe = recipeFor(host);
  if (!recipe || !siteHosts(host).includes(url.host)) return false;
  if (recipe.offerPath.test(url.pathname)) return true;
  const search = recipe.searchAddress?.(host, "", null);
  if (search) return url.pathname === new URL(search).pathname;
  return url.pathname === "/" || !!recipe.resultsPath?.test(url.pathname);
}

/**
 * Closing the run's tab closes its window, unless the member has put other tabs into it. A tab the
 * member has used for something else, also on the same site, stays open.
 */
export async function endWindow(close: boolean): Promise<void> {
  const tab = await ownTab();
  await chrome.storage.session.remove("ownTab");
  if (!tab || !close) return;
  const url = await chrome.tabs.get(tab.id).then((t) => t.url, () => undefined);
  if (url && showsRunPage(url, tab.host)) await chrome.tabs.remove(tab.id).catch(() => {});
}

/** A run that never ended (Chrome stopped the worker): its window goes, on the same terms. */
export async function closeLeftWindow(): Promise<void> {
  await endWindow(true);
}

/** `ownWindowFor`: the run opens its own window for this host instead of a tab. */
export function browserDeps(connection: Connection, ownWindowFor?: string): RunDeps {
  return {
    tabs: {
      open: async () =>
        ownWindowFor ? openWindow(ownWindowFor) : (await chrome.tabs.create({ url: "about:blank", active: true })).id!,
      go,
      get: (tabId) => chrome.tabs.get(tabId).then(({ url, status }) => ({ url, status }), () => null),
      show: (tabId) => chrome.tabs.update(tabId, { active: true }),
    },
    scripting: {
      run: async (tabId, func, args) =>
        (await chrome.scripting.executeScript({ target: { tabId }, func, args: args as never[] }))[0]?.result,
    },
    counter: {
      count: async (host) => Number((await opened())[host] ?? 0),
      add: async (host) => {
        const all = await opened();
        await chrome.storage.local.set({ opened: { ...all, [host]: Number(all[host] ?? 0) + 1 } });
      },
    },
    home: homeFor(connection),
    locks: navigator.locks,
    now: () => Date.now(),
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    pauseMs: PAUSE_MS,
  };
}
