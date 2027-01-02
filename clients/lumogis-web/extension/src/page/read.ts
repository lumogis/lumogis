// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Everything the extension reads from a page. Handed to chrome.scripting.executeScript, so it must
// stay self-contained: no import and no name from outside the function, or the built extension
// breaks. It only reads; what it returns is untrusted, because the page decides it.

export type ReadKind = "state" | "offers" | "text";

export function read(kind: ReadKind, pattern: string | null, hosts: string[]) {
  // The tab may have moved since the run last looked: another host's page is not read.
  if (location.protocol !== "https:" || !hosts.includes(location.host)) {
    if (kind !== "state") return null;
    return { address: location.href, status: 0, title: "", password: false, check: false, text: "", length: 0 };
  }
  const MONEY =
    /[$€£]\s?\d|\d([.,][-–—])?k?\s?([€£]|(EUR|Euros?|AUD|USD|GBP|CHF)\b)|\b(EUR|AUD|USD|GBP|CHF)\s?\d|^(free|for free|zu verschenken|gratis)$/i;
  const FURNITURE = "nav, header, footer, aside";
  const seen = new Map<Element, boolean>();

  const gone = (el: Element | null): boolean => {
    if (!el) return false;
    let value = seen.get(el);
    if (value === undefined) {
      const style = getComputedStyle(el);
      const clipped =
        style.overflow !== "visible" && el !== document.body && el !== document.documentElement &&
        (el.clientWidth <= 1 || el.clientHeight <= 1) && style.display !== "inline";
      value = style.display === "none" || Number(style.opacity) === 0 || clipped || gone(el.parentElement);
      seen.set(el, value);
    }
    return value;
  };
  const onPage = (rect: DOMRect): boolean =>
    rect.width > 0 && rect.height > 0 && rect.right + scrollX > 0 && rect.bottom + scrollY > 0;
  const visible = (el: Element): boolean =>
    getComputedStyle(el).visibility === "visible" && !gone(el) && onPage(el.getBoundingClientRect());
  const block = (el: Element): Element => {
    let at = el;
    while (at.parentElement && /^(inline|contents)/.test(getComputedStyle(at).display)) at = at.parentElement;
    return at;
  };
  const struck = (el: Element): boolean =>
    /^(del|s|strike)$/i.test(el.tagName) || getComputedStyle(el).textDecorationLine.includes("line-through");
  // The text a person sees, a line for each block. `skip` drops an element with all inside it.
  const lines = (root: Element, skip?: (el: Element) => boolean): string => {
    const out: string[] = [];
    let line = "";
    let last: Element | null = null;
    const range = document.createRange();
    const flush = (): void => {
      const text = line.replace(/\s+/g, " ").trim();
      if (text) out.push(text);
      line = "";
    };
    const walk = (el: Element): void => {
      for (const node of Array.from(el.childNodes)) {
        if (node.nodeType === Node.ELEMENT_NODE) {
          const child = node as Element;
          // A text area's text is what was typed into it.
          if (/^(script|style|noscript|template|textarea|select)$/i.test(child.tagName)) continue;
          if (!skip?.(child)) walk(child);
        } else if (node.nodeType === Node.TEXT_NODE && node.textContent?.trim()) {
          const style = getComputedStyle(el);
          if (style.visibility !== "visible" || parseFloat(style.fontSize) === 0 || gone(el)) continue;
          range.selectNodeContents(node);
          if (!onPage(range.getBoundingClientRect())) continue;
          const at = block(el);
          if (at !== last) flush();
          last = at;
          line += node.textContent;
        } else if (node.nodeType === Node.TEXT_NODE) line += " ";
      }
    };
    walk(root);
    flush();
    return out.join("\n");
  };

  if (kind === "state") {
    const big = (el: Element): boolean => {
      const rect = el.getBoundingClientRect();
      return rect.width >= 200 && rect.height >= 50 && visible(el);
    };
    const checkFrame = /recaptcha\/(api2|enterprise)|hcaptcha\.com|challenges\.cloudflare\.com|arkoselabs\.com|funcaptcha\.com|captcha-delivery\.com|px-captcha|perimeterx|px-cloud/i;
    const frames = Array.from(document.querySelectorAll("iframe")).filter(
      // reCAPTCHA's corner badge ("size=invisible") asks nothing of anyone.
      (f) => checkFrame.test(f.src) && !/size=invisible/.test(f.src),
    );
    const navigation = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
    const text = document.body ? lines(document.body) : "";
    return {
      address: location.href,
      status: (navigation as { responseStatus?: number } | undefined)?.responseStatus ?? 0,
      title: document.title.slice(0, 300),
      password: Array.from(document.querySelectorAll("input[type=password]")).some(visible),
      check: [...frames, ...Array.from(document.querySelectorAll("#px-captcha, .cf-turnstile"))].some(big),
      text: text.slice(0, 1500),
      length: text.length,
    };
  }

  if (kind === "offers") {
    const want = pattern === null ? null : new RegExp(pattern);
    const clean = (link: HTMLAnchorElement): URL | null => {
      let url: URL;
      try {
        url = new URL(link.href);
      } catch {
        return null;
      }
      if (url.protocol !== "https:" || url.host !== location.host || (want && !want.test(url.pathname))) return null;
      url.hash = "";
      if (want) url.search = "";
      for (const name of [...url.searchParams.keys()]) {
        if (/^(utm_.*|ref|fbclid|gclid)$/.test(name)) url.searchParams.delete(name);
      }
      return url;
    };
    // Digits and long slugs replaced, so that the offers of one list look alike.
    const shape = (url: URL): string =>
      url.pathname.split("/").map((s) => (/\d/.test(s) ? "#" : /[-_]|.{21}/.test(s) ? "*" : s)).join("/") +
      "?" + [...url.searchParams.keys()].sort().join("&");
    // "mountain-bike" and "mountain-bike-2" are two offers, though their shapes differ.
    const likeness = (url: URL): string => shape(url).replace(/\*/g, "#");
    // They are one list where a fixed part ("/ad/") goes before them; right under the site's root
    // "/desk-2" may well stand beside "/about-us".
    const listOf = (url: URL): string => (/[^/#?]/.test(likeness(url).split("?")[0]) ? likeness(url) : shape(url));
    const links = Array.from(document.querySelectorAll<HTMLAnchorElement>("a[href]"))
      .map((link) => ({ link, url: clean(link) }))
      .filter((l): l is { link: HTMLAnchorElement; url: URL } => !!l.url)
      .filter(({ link }) => visible(link) || (!gone(link) && !!link.querySelector("img")));
    const container = (link: HTMLAnchorElement, url: URL): Element => {
      const box = link.closest("li, article, [role=listitem]");
      if (!box) return link;
      // A box that holds other offers too is a list, not this offer's card. Without a recipe, a
      // link of another shape (the seller, "save") is no other offer.
      const others = Array.from(box.querySelectorAll<HTMLAnchorElement>("a[href]")).map(clean);
      return others.every((o) => !o || o.href === url.href || (!want && likeness(o) !== likeness(url))) ? box : link;
    };
    type Card = {
      shape: string; box: Element; link: HTMLAnchorElement; address: string;
      heading: boolean; picture: boolean; words: number;
    };
    const cards = new Map<string, Card>();
    const HEADINGS = "h1, h2, h3, h4, [role=heading]";
    for (const { link, url } of links) {
      if (!want && (link.closest(FURNITURE) || url.pathname === "/")) continue;
      const card = cards.get(url.href) ?? {
        shape: listOf(url), box: container(link, url), link, address: url.href, heading: false, picture: false, words: 0,
      };
      cards.set(url.href, card);
      // Over all links to the address: a card often has a picture link and a title link.
      card.heading ||= !!link.closest(HEADINGS) || !!link.querySelector(HEADINGS);
      card.picture ||= !!link.querySelector("img");
      card.words = Math.max(card.words, (link.textContent ?? "").trim().length);
    }
    const described = [...cards.values()].map((card) => {
      const all = lines(card.box, struck).split("\n").filter(Boolean);
      const prices = all.filter((l) => MONEY.test(l));
      const heading = card.box.querySelector(HEADINGS);
      const plain = all.find(
        (l) => !MONEY.test(l) && /\p{L}{2}/u.test(l) && !/^(sponsored|new|new listing|just listed|gesponsert|neu)$/i.test(l),
      );
      const picture = card.box.querySelector("img");
      const title =
        (heading && lines(heading).replace(/\n/g, " ")) || card.link.getAttribute("aria-label") || plain ||
        picture?.alt || "";
      return {
        ...card,
        title: title.slice(0, 300),
        priceText: prices.join("\n").slice(0, 100),
        filled: all.length > 0 || !!picture,
      };
    });
    let offers = described;
    if (!want) {
      const groups = new Map<string, typeof described>();
      for (const card of described) groups.set(card.shape, [...(groups.get(card.shape) ?? []), card]);
      const lists = [...groups.values()].filter(
        (g) => g.length >= 3 && g.filter((c) => c.priceText).length * 2 >= g.length && g.every((c) => c.filled),
      );
      // Seller or "save" links of the same cards make a list too. Of two lists in the same boxes the
      // one whose links carry the heading, then the picture, is the offers'; then the larger one,
      // then the one with the longer link texts. Lists in other boxes are compared by size only.
      const share = (g: typeof described, part: (c: Card) => number): number => g.reduce((n, c) => n + part(c), 0) / g.length;
      const rank = (a: typeof described, b: typeof described): number =>
        share(a, (c) => +c.heading) - share(b, (c) => +c.heading) ||
        share(a, (c) => +c.picture) - share(b, (c) => +c.picture) ||
        a.length - b.length ||
        share(a, (c) => c.words) - share(b, (c) => c.words);
      const sameCards = (a: typeof described, b: typeof described): boolean => {
        const boxes = new Set(b.map((c) => c.box));
        return a.filter((c) => boxes.has(c.box)).length * 2 > Math.min(a.length, b.length);
      };
      offers =
        lists
          .filter((g) => !lists.some((other) => sameCards(g, other) && rank(other, g) > 0))
          .sort((a, b) => b.length - a.length)[0] ?? [];
    }
    return offers.slice(0, 200).map(({ address, title, priceText }) => ({ address, title, priceText }));
  }

  const h1 = Array.from(document.querySelectorAll("h1")).find(visible) ?? null;
  // Other offers under a heading of their own: the heading and what follows it, up to the next
  // heading of the same or a higher level.
  const HEADING = "h1, h2, h3, h4, h5, h6, [role=heading]";
  const level = (el: Element): number => Number(el.getAttribute("aria-level") || /^h([1-6])$/i.exec(el.tagName)?.[1] || 2);
  const others = new Set<Element>();
  for (const heading of Array.from(document.querySelectorAll("h2, h3, h4, h5, h6, [role=heading]"))) {
    const words = heading.textContent ?? "";
    if (
      !/similar|you may also|more from|related|sponsored (items|listings)|ähnliche|mehr von|auch (interessieren|gefallen)/i.test(words) ||
      !visible(heading)
    ) continue;
    // A heading in a wrapper of its own (perhaps with "see all"): what follows the wrapper.
    let box = heading;
    while (
      box.parentElement && box.parentElement !== document.body && !box.parentElement.querySelector("h1") &&
      (box.parentElement.textContent ?? "").trim().length - words.trim().length <= 30
    ) box = box.parentElement;
    others.add(box);
    for (let next = box.nextElementSibling; next; next = next.nextElementSibling) {
      // A heading inside a list or a link is another offer's title, not the next section.
      const ends = [next, ...Array.from(next.querySelectorAll(HEADING))].some(
        (h) => h.matches(HEADING) && !h.closest("li, a, [role=listitem]") && level(h) <= level(heading),
      );
      if (ends) break;
      others.add(next);
    }
  }
  const drop = (el: Element): boolean =>
    el.matches(`${FURNITURE}, [contenteditable]:not([contenteditable=false])`) ||
    (el.tagName === "FORM" && !(h1 && el.contains(h1))) || others.has(el) || struck(el);
  const own = h1?.closest("main, article, [role=main]");
  let text = own ? lines(own, drop) : "";
  // Little more than the title there: the description is somewhere else.
  if (text.length < 200 && document.body) text = lines(document.body, drop);
  const title = (h1 ? lines(h1).replace(/\n/g, " ") : "") || document.title;
  // One character more than is read, so that the panel can say the text was cut.
  return { address: location.href, title: title.slice(0, 300), text: text.slice(0, 6001) };
}
