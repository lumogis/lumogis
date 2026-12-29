// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// A marketplace and a browser tab in memory, failing the way Chrome does: an error page makes
// executeScript reject, a site without permission gives a tab no address, a closed tab is gone.

import { vi } from "vitest";

import { HomeError, type Home, type OfferRequest } from "../../extension/src/home";
import { fill } from "../../extension/src/page/fill";
import { read } from "../../extension/src/page/read";
import { scroll } from "../../extension/src/page/scroll";
import type { RunDeps } from "../../extension/src/run";
import type { Card, OfferFields } from "../../extension/src/types";

export const HOST = "market.test";

export const fields = (over: Partial<OfferFields> = {}): OfferFields => ({
  what_is_offered: "bike", kind: "for_sale", already_sold: false, works: "yes", total_price: null, fits_wish: true,
  asks_payment_elsewhere: false, text_aimed_at_assistants: false, ...over,
});

export type FakePage = {
  status?: number;
  /** Chrome's own error page, as for a 429 without a body. */
  errorPage?: boolean;
  password?: boolean;
  check?: boolean;
  text?: string | ((ms: number) => string);
  /** The page draws its text (and a password field) only this long after loading. */
  drawnAfter?: number;
  /** The page changes its own address this long after loading. */
  rewrite?: { to: string; after: number };
  redirect?: string;
  slow?: boolean;
  cards?: Card[] | ((ms: number) => Card[]);
};

export const cards = (n: number): Card[] =>
  Array.from({ length: n }, (_, i) => ({ address: `https://${HOST}/ad/${i + 1}`, title: `Bike number ${i + 1}`, priceText: `$${i + 1}` }));

const held = new Set<string>();
/** As navigator.locks with ifAvailable: null while held, free again when the callback settles. */
const locks = {
  request: async (name: string, _options: LockOptions, callback: (lock: Lock | null) => unknown) => {
    await Promise.resolve();
    if (held.has(name)) return callback(null);
    held.add(name);
    try {
      return await callback({ name, mode: "exclusive" });
    } finally {
      held.delete(name);
    }
  },
} as unknown as RunDeps["locks"];

export function fakeBrowser(pages: Record<string, FakePage> = {}, options: { front?: Card[]; results?: Card[]; host?: string; alsoAllowed?: string } = {}) {
  const host = options.host ?? HOST;
  const results = `https://${host}/search?q=bike`;
  const all: Record<string, FakePage> = {
    [`https://${host}/`]: { cards: options.front ?? [] },
    [results]: { cards: options.results ?? cards(3) },
    ...pages,
  };
  const opened: Array<{ address: string; at: number }> = [];
  const read_: string[] = [];
  const counts = new Map<string, number>();
  let tab: { url: string; loaded: boolean } | null = null;
  let shown = 0;
  const scripted = new Set<string>();
  let loadedAt = 0;
  let beforeScript = (_name: string, _kind: unknown): void => {};
  const readable = (address: string): boolean => [host, options.alsoAllowed].includes(new URL(address).host);

  const page = (): FakePage => all[tab!.url] ?? {};
  const goTo = (address: string, ms: number): Promise<void> => {
    opened.push({ address, at: Date.now() });
    const target = all[address]?.redirect ?? address;
    return new Promise((resolve) => {
      setTimeout(() => {
        if (tab) tab = { url: target, loaded: true };
        loadedAt = Date.now();
        const rewrite = all[target]?.rewrite;
        if (rewrite) {
          // The same document at another address.
          all[rewrite.to] = { ...all[target], rewrite: undefined };
          setTimeout(() => tab?.url === target && (tab = { url: rewrite.to, loaded: true }), rewrite.after);
        }
        resolve();
      }, all[address]?.slow ? 60_000 : ms);
    });
  };

  const readOffer = vi.fn(async (request: OfferRequest, signal: AbortSignal) => {
    void signal;
    read_.push(request.text);
    return fields();
  });
  const home: Home = { status: vi.fn(async () => ({ api: 1, model: "Gemma", model_tested: true })), readOffer };

  const fill_ = vi.fn((kind: string): string => {
    if (kind !== "search") return "no_field";
    // A search takes a while: the front page is still there at the first looks.
    void goTo(results, 1800);
    return "submitted";
  });

  const deps: RunDeps = {
    tabs: {
      open: async () => {
        tab = { url: "about:blank", loaded: true };
        return 1;
      },
      go: async (_id, address) => {
        if (!tab) throw new Error("No tab with id: 1.");
        await goTo(address, 100);
      },
      get: async () => {
        if (!tab) return null;
        // Without the permission Chrome leaves the address out.
        const url = readable(tab.url) ? tab.url : undefined;
        return { url, status: tab.loaded ? "complete" : "loading" };
      },
      show: async () => void shown++,
    },
    scripting: {
      run: async (_id, func, args) => {
        if (!tab) throw new Error("No tab with id: 1.");
        beforeScript(func === (fill as unknown) ? "fill" : func === (scroll as unknown) ? "scroll" : "read", args[0]);
        scripted.add(new URL(tab.url).host);
        if (!readable(tab.url)) throw new Error("Cannot access contents of the page. Extension manifest must request permission to access the respective host.");
        const at = page();
        if (at.errorPage) throw new Error("Frame with ID 0 is showing error page");
        // As the page functions: nothing is written or read on a host the run did not name.
        const on = new URL(tab.url).host;
        if (func === (fill as unknown)) return on === args[2] ? fill_(args[0] as string) : "left_site";
        if (func === (scroll as unknown)) return undefined;
        if (func !== (read as unknown)) throw new Error("unknown script");
        const kind = args[0] as string;
        if (!(args[2] as string[]).includes(on)) {
          return kind === "state" ? { address: tab.url, status: 0, title: "", password: false, check: false, text: "", length: 0 } : null;
        }
        const ms = Date.now() - loadedAt;
        const drawn = ms >= (at.drawnAfter ?? 0);
        const full = typeof at.text === "function" ? at.text(ms) : (at.text ?? "A bike for sale, $5. ".repeat(100));
        const text = drawn ? full : "Loading";
        if (kind === "state") {
          return { address: tab.url, status: at.status ?? 200, title: "t", password: drawn && !!at.password, check: !!at.check, text: text.slice(0, 1500), length: text.length };
        }
        if (kind === "offers") return (typeof at.cards === "function" ? at.cards(ms) : at.cards) ?? [];
        return { address: tab.url, title: "Bike", text };
      },
    },
    counter: {
      count: async (h) => counts.get(h) ?? 0,
      add: async (h) => void counts.set(h, (counts.get(h) ?? 0) + 1),
    },
    home,
    locks,
    now: () => Date.now(),
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    pauseMs: 5000,
  };

  return {
    deps, opened, goTo, pages: all, sent: read_, counts, home, readOffer, fill: fill_,
    shown: () => shown,
    /** The hosts a script was run on. */
    scripted: () => [...scripted],
    /** Called just before each script runs, after the run's own look at the tab. */
    onScript: (hook: typeof beforeScript) => void (beforeScript = hook),
    /** The member takes the tab somewhere else, or closes it. */
    member: (address: string | null) => void (tab = address === null ? null : { url: address, loaded: true }),
    unavailable: () => new HomeError("unreachable"),
  };
}
