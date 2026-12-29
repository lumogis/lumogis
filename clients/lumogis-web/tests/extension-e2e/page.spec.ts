// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The functions handed to executeScript, in a browser with layout (jsdom has neither layout nor
// innerText). Each runs on its own, as Chrome runs it: from its source text.

import { expect, test, type Page } from "@playwright/test";

import { fill, type FillKind } from "../../extension/src/page/fill";
import { read, type ReadKind } from "../../extension/src/page/read";
import { scroll } from "../../extension/src/page/scroll";

const HOST = "market.test";
// Requests Playwright doesn't route (favicons) go nowhere: no proxy, every name is this machine.
test.use({
  launchOptions: {
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH,
    args: ["--no-proxy-server", "--host-resolver-rules=MAP * 127.0.0.1:1"],
  },
});

async function show(page: Page, html: string, path = "/", status = 200, origin = `https://${HOST}`): Promise<void> {
  await page.route("**/*", (route) =>
    route.request().resourceType() === "document" && route.request().url().startsWith(`${origin}/`)
      ? route.fulfill({ status, contentType: "text/html; charset=utf-8", body: html })
      : route.fulfill({ status: 200, contentType: "text/html", body: "" }),
  );
  await page.goto(`${origin}${path}`);
}

type Found = {
  address: string;
  title: string;
  text: string;
  priceText: string;
  status: number;
  password: boolean;
  check: boolean;
};
const readIn = <T = Found>(page: Page, kind: ReadKind, pattern: string | null = null): Promise<T> =>
  page.evaluate(`(${read.toString()})(${JSON.stringify(kind)}, ${JSON.stringify(pattern)}, ["${HOST}"])`) as Promise<T>;
const fillIn = (page: Page, kind: FillKind, value: string): Promise<string> =>
  page.evaluate(`(${fill.toString()})(${JSON.stringify(kind)}, ${JSON.stringify(value)}, "${HOST}")`) as Promise<string>;

const HIDDEN = `
  <p>seen</p>
  <p style="display:none">hidden-display</p>
  <p style="visibility:hidden">hidden-visibility</p>
  <p style="font-size:0">hidden-size</p>
  <p style="position:absolute;left:-9999px">hidden-off</p>
  <p style="opacity:0">hidden-opacity</p>
  <div style="width:1px;height:1px;overflow:hidden"><p>hidden-clipped</p></div>
  <input type="text" value="typed-value"><textarea>typed-area</textarea>`;

test.describe("state", () => {
  test("reads only what a person sees, and the response status", async ({ page }) => {
    await show(page, HIDDEN, "/x", 429);
    const state = await readIn(page, "state");
    expect(state.text).toBe("seen");
    expect(state).toMatchObject({ status: 429, password: false, check: false, address: `https://${HOST}/x` });
  });

  test("sees a visible password field only", async ({ page }) => {
    await show(page, `<div style="display:none"><input type="password"></div>`);
    expect((await readIn(page, "state")).password).toBe(false);
    await show(page, `<input type="password">`);
    expect((await readIn(page, "state")).password).toBe(true);
  });

  for (const [name, html, check] of [
    ["a visible reCAPTCHA", `<iframe src="https://www.google.com/recaptcha/api2/anchor" width="304" height="78"></iframe>`, true],
    ["a visible hCaptcha", `<iframe src="https://newassets.hcaptcha.com/x" width="304" height="78"></iframe>`, true],
    ["a Turnstile box", `<div class="cf-turnstile" style="width:300px;height:65px"></div>`, true],
    ["a DataDome frame", `<iframe src="https://geo.captcha-delivery.com/captcha/" width="400" height="400"></iframe>`, true],
    ["a hidden frame", `<iframe src="https://www.google.com/recaptcha/api2/anchor" style="visibility:hidden" width="304" height="78"></iframe>`, false],
    ["a tiny frame", `<iframe src="https://challenges.cloudflare.com/x" width="1" height="1"></iframe>`, false],
    ["the corner badge", `<iframe src="https://www.google.com/recaptcha/api2/anchor?size=invisible" width="256" height="60"></iframe>`, false],
    ["an advert frame", `<iframe src="https://ads.example/x" width="300" height="250"></iframe>`, false],
  ] as const) {
    test(`a check frame: ${name}`, async ({ page }) => {
      await show(page, html);
      expect((await readIn(page, "state")).check).toBe(check);
    });
  }
});

test.describe("search", () => {
  const form = (fields: string, attributes = "") => `<form action="/search" ${attributes}>${fields}</form>`;

  for (const [name, field] of [
    ["a search field", `<input name="a"><input type="search" name="x">`],
    ["the searchbox role", `<input name="a"><input role="searchbox" name="x">`],
    ["a placeholder", `<input name="a"><input name="x" placeholder="Suche in allen Kategorien">`],
    ["a label", `<input name="a"><label>Keyword<input name="x"></label>`],
    ["the name q", `<input name="a"><input name="q">`],
  ]) {
    test(`finds ${name} and sends its form`, async ({ page }) => {
      await show(page, form(field));
      expect(await Promise.all([page.waitForURL("**/search?**"), fillIn(page, "search", "red bike")]).then((r) => r[1])).toBe("submitted");
      expect([...new URL(page.url()).searchParams.values()]).toContain("red bike");
      expect(new URL(page.url()).searchParams.get("a") ?? "").toBe("");
    });
  }

  test("presses Enter when there is no form", async ({ page }) => {
    await show(page, `<input type="search"><script>document.querySelector("input").addEventListener("keydown", (e) => { if (e.key === "Enter") document.title = "entered " + e.target.value })</script>`);
    expect(await fillIn(page, "search", "bike")).toBe("submitted");
    expect(await page.title()).toBe("entered bike");
  });

  test("finds no field", async ({ page }) => {
    await show(page, `<input name="name"><input type="search" style="display:none">`);
    expect(await fillIn(page, "search", "bike")).toBe("no_field");
  });

  for (const [name, html] of [
    ["a password field", form(`<input type="search"><input type="password">`)],
    ["an email field", form(`<input type="search"><input type="email">`)],
    ["a telephone field", form(`<input type="search"><input type="tel">`)],
    ["a file field", form(`<input type="search"><input type="file">`)],
    ["a card field", form(`<input type="search"><input autocomplete="cc-number">`)],
    ["a one-time code", form(`<input type="search"><input autocomplete="one-time-code">`)],
    ["a textarea", form(`<input type="search"><textarea></textarea>`)],
    ["a POST method", form(`<input type="search">`, `method="post"`)],
    ["a POST method hidden by a field's name", form(`<input type="search"><input type="hidden" name="method" value="get">`, `method="post"`)],
    ["an action on another site", `<form action="https://other.test/search"><input type="search"></form>`],
    ["an action hidden by a field's name", `<form action="https://other.test/s"><input type="search"><input name="action" value="/x"></form>`],
    ["a field joined from outside", form(`<input type="search">`, `id="f"`) + `<input type="password" form="f">`],
    ["a second, harmless field after it", form(`<input type="search"><input type="password">`) + form(`<input name="q">`)],
  ]) {
    test(`refuses a form with ${name}`, async ({ page }) => {
      await show(page, `${html}<script>addEventListener("submit", (e) => { e.preventDefault(); document.title = "sent" })</script>`);
      expect(await fillIn(page, "search", "bike")).toBe("refused");
      expect(await page.title()).toBe("");
      expect(await page.locator("input[type=search]").inputValue()).toBe("");
    });
  }
});

/** A page that would bid as soon as something is entered; returns what it asked for. */
async function bidding(page: Page, html: string): Promise<string[]> {
  const sent: string[] = [];
  page.on("request", (r) => void (r.url().includes("/place-bid") && sent.push(r.url())));
  await show(page, `${html}<script>
    const bid = () => fetch("/place-bid", { method: "POST" });
    addEventListener("submit", (e) => { e.preventDefault(); bid(); });
    addEventListener("keydown", (e) => { if (e.key === "Enter") bid(); });
  </script>`);
  return sent;
}

test.describe("filters", () => {
  test("writes the highest price into the maximum field, not the minimum", async ({ page }) => {
    await show(page, `<form action="/s"><input name="min" aria-label="Minimum price"><input name="hi" aria-label="Maximum price"></form>`);
    await Promise.all([page.waitForURL("**/s?**"), fillIn(page, "max_price", "150")]);
    expect(new URL(page.url()).search).toBe("?min=&hi=150");
  });

  test("takes a field labelled To", async ({ page }) => {
    await show(page, `<fieldset><legend>Price</legend><label>From<input name="a"></label><label>To<input type="number" name="b"></label></fieldset>`);
    expect(await fillIn(page, "max_price", "90")).toBe("set");
    expect(await page.locator("[name=b]").inputValue()).toBe("90");
  });

  for (const [name, html] of [
    ["a group label", `<div role="group" aria-label="Preis"><label>bis<input name="b"></label></div>`],
    ["a sibling heading", `<h3>Price</h3><div><label>Max<input name="b"></label></div>`],
    ["a name in the field itself", `<input name="price_max">`],
  ]) {
    test(`takes a maximum field named by ${name}`, async ({ page }) => {
      await show(page, html);
      expect(await fillIn(page, "max_price", "90")).toBe("set");
    });
  }

  for (const [name, html] of [
    ["only says maximum", `<label>Your maximum<input></label>`],
    ["is labelled To under another heading", `<h3>Year</h3><label>To<input></label>`],
    ["is a bid with a handled form", `<form id="f"><label>Your max bid <input type="number" name="amount"></label><button>Place bid</button></form>`],
    ["is a bid without a form", `<label>Maximum bid <input type="text"></label>`],
  ]) {
    test(`does not take a field that ${name}`, async ({ page }) => {
      const sent = await bidding(page, html);
      expect(await fillIn(page, "max_price", "250")).toBe("no_field");
      expect(await page.locator("input").inputValue()).toBe("");
      expect(sent).toEqual([]);
    });
  }

  for (const [name, html] of [
    ["a form without method, handled by script", `<form id="f"><label>Max price <input name="amount"></label><button>Place bid</button></form>`],
    ["no form, with an Enter listener", `<div><label>Max price <input></label><button>Place bid</button></div>`],
    ["a button joined from outside", `<form id="f"><label>Max price <input></label></form><button form="f">Buy now</button>`],
    ["a form named for it", `<form name="placeBid"><label>Max price <input></label></form>`],
    ["a field named for it", `<form><label>Max price <input name="maxBid"></label></form>`],
    ["a German button", `<form><label>Höchstpreis <input></label><button>Jetzt bieten</button></form>`],
    ["an offer button", `<form><label>Max price <input></label><button>Make an offer</button></form>`],
    ["an offer field", `<form><label>Max price of your offer <input></label></form>`],
    ["a message button", `<form><label>Max price <input></label><input type="submit" value="Send"></form>`],
  ]) {
    test(`refuses a price field with ${name}`, async ({ page }) => {
      const sent = await bidding(page, html);
      expect(await fillIn(page, "max_price", "250")).toBe("refused");
      expect(await page.locator("input:not([type=submit])").inputValue()).toBe("");
      expect(sent).toEqual([]);
    });
  }

  test("does not mistake harmless words for them", async ({ page }) => {
    await show(page, `<form action="/s" id="payload-display" aria-label="Offers nearby"><label>Max price <input name="sender_city_bidet"></label><button>Show offers</button></form>`);
    expect(await fillIn(page, "max_price", "9")).toBe("set");
  });

  test("refuses a search field and a distance choice the same way", async ({ page }) => {
    const sent = await bidding(page, `<form><input type="search"><button>Send message</button></form>
      <div><label>Radius<select><option>10 km</option></select></label><button>Buy</button></div>`);
    expect(await fillIn(page, "search", "bike")).toBe("refused");
    expect(await fillIn(page, "distance", "5")).toBe("refused");
    expect(sent).toEqual([]);
  });

  test("searches where the box asks what to buy, beside a messages button", async ({ page }) => {
    await show(page, `<div><input type="search" placeholder="What do you want to buy?"><button>Messages</button></div>`);
    expect(await fillIn(page, "search", "bike")).toBe("submitted");
  });

  test("takes the smallest distance choice that is at least the value", async ({ page }) => {
    await show(page, `<label>Umkreis<select><option value="0">Ganzer Ort</option><option value="100">+ 100 km</option><option value="10">+ 10 km</option><option value="50">+ 50 km</option></select></label>`);
    expect(await fillIn(page, "distance", "20")).toBe("wider");
    expect(await page.locator("select").inputValue()).toBe("50");
    expect(await fillIn(page, "distance", "10")).toBe("set");
    expect(await fillIn(page, "distance", "500")).toBe("no_field");
  });

  test("counts miles as miles, when the option says so", async ({ page }) => {
    for (const unit of ["miles", "mi", "Meilen"]) {
      await show(page, `<label>Radius<select>${[5, 10, 25].map((n) => `<option value="${n}">${n} ${unit}</option>`).join("")}</select></label>`);
      expect(await fillIn(page, "distance", "10")).toBe("wider");
      expect(await page.locator("select").inputValue()).toBe("10");
    }
  });

  for (const [name, html] of [
    ["the label", `<label>Radius (miles)<select><option>5</option><option>10</option><option>25</option></select></label>`],
    ["the legend of a list", `<fieldset><legend>Miles</legend><select aria-label="Radius"><option>5</option><option>10</option><option>25</option></select></fieldset>`],
    ["the group of a list", `<div role="group" aria-label="Distance in miles"><select name="radius"><option>5</option><option>10</option><option>25</option></select></div>`],
  ]) {
    test(`takes the unit from ${name} when the option names none`, async ({ page }) => {
      await show(page, html);
      expect(await fillIn(page, "distance", "10")).toBe("wider");
      expect(await page.locator("select").inputValue()).toBe("10");
      expect(await fillIn(page, "distance", "30")).toBe("wider");
      expect(await page.locator("select").inputValue()).toBe("25");
    });
  }

  test("takes the unit of distance radios from their legend", async ({ page }) => {
    await show(page, `<fieldset><legend>Distance (miles)</legend>${[5, 10, 25].map((n) => `<label><input type="radio" name="d" value="${n}">${n}</label>`).join("")}</fieldset>`);
    expect(await fillIn(page, "distance", "10")).toBe("wider");
    expect(await page.locator("input:checked").getAttribute("value")).toBe("10");
  });

  for (const [name, html] of [
    ["an option naming km and miles", `<label>Radius<select><option>10 km (6 miles)</option></select></label>`],
    ["miles first, then km", `<label>Radius<select><option>6 miles (10 km)</option></select></label>`],
    ["km against the label", `<label>Radius (miles)<select><option>10 km</option></select></label>`],
    ["minutes, which are not miles", `<label>Radius<select><option>10 min</option></select></label>`],
    ["both units in the label", `<label>Radius in km or miles<select><option>10</option></select></label>`],
  ]) {
    test(`reads ${name} as 10 km`, async ({ page }) => {
      await show(page, html);
      expect(await fillIn(page, "distance", "10")).toBe("set");
    });
  }

  test("sets a distance radio by change, without a click", async ({ page }) => {
    await show(page, `<fieldset><legend>Distance</legend><label><input type="radio" name="d" value="5">5 km</label><label><input type="radio" name="d" value="25">25 km</label></fieldset>
      <script>addEventListener("click", () => document.title = "clicked"); addEventListener("change", (e) => document.title += "changed " + e.target.value)</script>`);
    expect(await fillIn(page, "distance", "8")).toBe("wider");
    expect(await page.title()).toBe("changed 25");
  });

  const WRITING = [
    "Save search", "Alert me", "Subscribe", "Publish", "Post ad", "Sell", "Order", "Book", "Reserve", "Speichern",
    "Verkaufen", "Bestellen", "Jetzt buchen", "Reservieren", "Inserieren", "Abonnieren",
  ];
  for (const word of WRITING) {
    test(`sets no filter beside a button saying ${word}`, async ({ page }) => {
      const sent = await bidding(page, `<form><label>Max price <input></label><label>Radius<select><option>1 km</option><option>10 km</option></select></label><button>${word}</button></form>`);
      expect(await fillIn(page, "max_price", "250")).toBe("refused");
      expect(await fillIn(page, "distance", "10")).toBe("refused");
      expect(await page.locator("input").inputValue()).toBe("");
      expect(await page.locator("select").inputValue()).toBe("1 km");
      expect(sent).toEqual([]);
    });
  }

  test("sets no filter in a form or a box named for writing", async ({ page }) => {
    await show(page, `<form name="saveSearch"><label>Max price <input></label></form>
      <div><label>Radius<select name="alert_radius"><option>10 km</option></select></label></div>`);
    expect(await fillIn(page, "max_price", "9")).toBe("refused");
    expect(await fillIn(page, "distance", "9")).toBe("refused");
  });

  test("takes those words only whole, and not for the search field", async ({ page }) => {
    await show(page, `<form action="/s" id="bookshop-postcode"><label>Max price <input name="border"></label><button>Show saved sellers</button></form>`);
    expect(await fillIn(page, "max_price", "9")).toBe("set");
    await show(page, `<label>Distance from post code<select name="sort_order"><option>10 km</option></select></label>`);
    expect(await fillIn(page, "distance", "10")).toBe("set");
    await show(page, `<div><input type="search" placeholder="Book or post"><button>Save search</button></div>`);
    expect(await fillIn(page, "search", "bike")).toBe("submitted");
  });

  test("leaves a filter in an unsafe form alone", async ({ page }) => {
    await show(page, `<form method="post"><label>Radius<select><option>10 km</option></select></label><input aria-label="max price"></form>`);
    expect(await fillIn(page, "distance", "5")).toBe("refused");
    expect(await fillIn(page, "max_price", "5")).toBe("refused");
  });
});

test.describe("on another host, or without https", () => {
  const html = `<form action="/s"><input type="search"><label>Max price <input></label>
    <label>Radius<select><option>1 km</option><option>10 km</option></select></label></form>
    <h1>SECRET $5</h1><ul><li><a href="/itm/1">SECRET $5</a></li></ul><div style="height:3000px"></div>`;

  for (const origin of ["https://other.test", `http://${HOST}`]) {
    test(`fill writes nothing on ${origin}`, async ({ page }) => {
      await show(page, html, "/", 200, origin);
      for (const kind of ["search", "max_price", "distance"] as const) {
        expect(await fillIn(page, kind, "10")).toBe("left_site");
      }
      for (const input of await page.locator("input").all()) expect(await input.inputValue()).toBe("");
      expect(await page.locator("select").inputValue()).toBe("1 km");
    });

    test(`scroll stays put on ${origin}`, async ({ page }) => {
      await show(page, html, "/", 200, origin);
      await page.evaluate(`(${scroll.toString()})("${HOST}")`);
      expect(await page.evaluate(() => window.scrollY)).toBe(0);
    });

    test(`read returns nothing of the page on ${origin}`, async ({ page }) => {
      await show(page, html, "/", 200, origin);
      expect(await readIn(page, "text")).toBeNull();
      expect(await readIn(page, "offers", "^/itm/\\d+")).toBeNull();
      const state = await readIn(page, "state");
      expect(state).toMatchObject({ address: `${origin}/`, title: "", text: "" });
      expect(JSON.stringify(state)).not.toContain("SECRET");
    });
  }

  test("scroll scrolls on the run's host", async ({ page }) => {
    await show(page, html);
    await page.evaluate(`(${scroll.toString()})("${HOST}")`);
    expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  });
});

test.describe("offers", () => {
  test("by the recipe's pattern: one for each address, struck prices left out, query dropped", async ({ page }) => {
    await show(page, `<ul>
      <li><a href="/itm/11?x=1#a"><img src="/i"></a><a href="/itm/11?x=2"><h3>Red bike</h3></a><del>$200</del> <span>$150</span></li>
      <li><a href="/itm/12"><h3>Blue bike</h3></a><span style="text-decoration:line-through">$99</span><span>$80</span></li>
      <li style="display:none"><a href="/itm/13">Hidden $1</a></li>
      <li><a href="https://other.test/itm/14">Elsewhere $1</a></li>
      <li><a href="http://market.test/itm/15">Plain http $1</a></li>
      <li><a href="/help">Help $1</a></li></ul>`);
    expect(await readIn<Found[]>(page, "offers", "^/itm/\\d+")).toEqual([
      { address: `https://${HOST}/itm/11`, title: "Red bike", priceText: "$150" },
      { address: `https://${HOST}/itm/12`, title: "Blue bike", priceText: "$80" },
    ]);
  });

  test("a card's link inside a hidden box does not count", async ({ page }) => {
    await show(page, `<div style="display:none"><a href="/itm/1"><img src="/i">hidden $1</a></div><a href="/itm/2">Shown $2</a>`);
    expect((await readIn<Found[]>(page, "offers", "^/itm/\\d+")).map((o) => o.address)).toEqual([`https://${HOST}/itm/2`]);
  });

  test("prices written the European way are prices", async ({ page }) => {
    const prices = ["1.200,- €", "150,- €", "1,200 AUD", "80 Euro"];
    await show(page, prices.map((p, i) => `<article><a href="/itm/${i}">Desk ${i}</a><p>${p}</p></article>`).join(""));
    expect((await readIn<Found[]>(page, "offers", "^/itm/\\d+")).map((o) => o.priceText)).toEqual(prices);
  });

  test("by shape: the list with prices, not the menus", async ({ page }) => {
    const nav = [1, 2, 3, 4, 5].map((n) => `<li><a href="/category/${n}">Category ${n} from $${n}</a></li>`).join("");
    const ads = ["red-city-bike", "blue-road-bike", "old-bmx-bike"]
      .map((slug, i) => `<div><a href="/ad/${slug}-${i}?utm_source=x&ref=y&id=${i}"><img src="/i"><p>${slug}</p><p>${i + 1}0 €</p></a></div>`)
      .join("");
    const tips = [1, 2, 3, 4].map((n) => `<a href="/blog/post-${n}/read">Tip ${n}</a>`).join(" ");
    await show(page, `<nav><ul>${nav}</ul></nav>${ads}<div>${tips}</div><footer><ul>${nav}</ul></footer>`);
    const offers = await readIn<Found[]>(page, "offers");
    expect(offers.map((o) => o.priceText)).toEqual(["10 €", "20 €", "30 €"]);
    expect(offers[0].address).toBe(`https://${HOST}/ad/red-city-bike-0?id=0`);
  });

  test("by shape: offers told apart by their query", async ({ page }) => {
    await show(page, [1, 2, 3].map((n) => `<article><a href="/item.php?id=${n}">Desk ${n}</a> $${n}</article>`).join(""));
    expect((await readIn<Found[]>(page, "offers")).map((o) => o.address)).toHaveLength(3);
  });

  const SLUGS = ["oak-desk", "pine-desk", "old-desk"];
  const card = (i: number, before: string, title: string, after: string) =>
    `<li>${before}${title}<p>$${i + 1}0</p>${after}</li>`;
  const plain = (i: number) => `<a href="/ad/${SLUGS[i]}">Solid wooden desk ${i}</a>`;
  const seller = (i: number) => `<a href="/seller/${["anna", "ben", "carl"][i]}">Seller with a very long shop name ${i}</a>`;
  const save = (i: number) => `<a href="/save?id=${i}">Save this to your list for later ${i}</a>`;
  const category = `<a href="/category/desks">Desks</a>`;
  const found = async (page: Page, items: string[]) => {
    await show(page, `<ul>${items.join("")}</ul>`);
    return (await readIn<Found[]>(page, "offers")).map((o) => [new URL(o.address).pathname, o.priceText]);
  };
  const expected = SLUGS.map((slug, i) => [`/ad/${slug}`, `$${i + 1}0`]);

  for (const [name, item] of [
    ["a seller link after the offer", (i: number) => card(i, "", plain(i), `<a href="/seller/anna">Anna</a>`)],
    ["a seller link of its own after the offer", (i: number) => card(i, "", `<h3>${plain(i)}</h3>`, seller(i))],
    ["a seller link before the offer", (i: number) => card(i, seller(i), `<h3>${plain(i)}</h3>`, "")],
    ["a seller with a picture before a title in a heading", (i: number) =>
      card(i, `<a href="/seller/${i}"><img src="/i">Anna ${i}</a>`, `<h3>${plain(i)}</h3>`, "")],
    ["a heading inside the offer's link", (i: number) =>
      card(i, seller(i), `<a href="/ad/${SLUGS[i]}"><h3>Desk ${i}</h3></a>`, "")],
    ["a pictured offer link and no heading", (i: number) =>
      card(i, seller(i), `<a href="/ad/${SLUGS[i]}"><img src="/i"></a>${plain(i)}`, save(i))],
    ["a save link and a category link", (i: number) => card(i, save(i) + category, `<h3>${plain(i)}</h3>`, "")],
    ["plain text links only, the seller first", (i: number) =>
      card(i, `<a href="/seller/${i}">Anna ${i}</a>`, plain(i), `<a href="/save?id=${i}">Save</a>`)],
  ] as const) {
    test(`by shape: cards with ${name}`, async ({ page }) => {
      expect(await found(page, [0, 1, 2].map(item))).toEqual(expected);
    });
  }

  test("by shape: titles with and without a number are one list, and the sellers don't win", async ({ page }) => {
    const slugs = ["oak-desk", "pine-desk-2", "old-desk", "desk-1950"];
    await show(page, `<ul>${slugs.map((s, i) => `<li><a href="/seller/shop-${i}">Shop ${i}</a><h3><a href="/ad/${s}">${s}</a></h3><p>$${i + 1}0</p></li>`).join("")}</ul>`);
    expect((await readIn<Found[]>(page, "offers")).map((o) => o.title)).toEqual(slugs);
  });

  test("by shape: offers right under the root are not mixed with the site's other pages", async ({ page }) => {
    const pages = ["about-us", "our-prices", "how-it-works", "terms-of-use", "help-center"].map((s) => `<p><a href="/${s}">${s}</a></p>`).join("");
    const desks = [1, 2, 3, 4].map((n) => `<article><a href="/desk-${n}">Desk ${n}</a><p>$${n}0</p></article>`).join("");
    await show(page, pages + desks);
    expect((await readIn<Found[]>(page, "offers")).map((o) => o.title)).toEqual(["Desk 1", "Desk 2", "Desk 3", "Desk 4"]);
  });

  test("by shape: two tags on each card do not beat the offers by their number", async ({ page }) => {
    const tags = (i: number) => `<a href="/tag/${2 * i}">Tag</a><a href="/tag/${2 * i + 1}">Tag</a>`;
    expect(await found(page, [0, 1, 2].map((i) => card(i, tags(i), `<h3>${plain(i)}</h3>`, "")))).toEqual(expected);
  });

  test("by shape: a small headed list elsewhere does not beat a larger plain one", async ({ page }) => {
    const news = [1, 2, 3].map((n) => `<article><h3><a href="/news/${n}">News ${n}</a></h3> $${n}</article>`).join("");
    const desks = [1, 2, 3, 4].map((n) => `<article><a href="/ad/${n}">Desk ${n}</a><p>$${n}0</p></article>`).join("");
    await show(page, news + desks);
    expect((await readIn<Found[]>(page, "offers")).map((o) => o.title)).toEqual(["Desk 1", "Desk 2", "Desk 3", "Desk 4"]);
  });

  test("by shape: a box of several offers gives none of them another's price", async ({ page }) => {
    // Each li holds two offers whose slugs differ only in a number.
    const offer = (slug: string, price: number) => `<div><a href="/ad/${slug}">${slug}</a> $${price}</div>`;
    const items = ["mountain-bike", "road-bike", "city-bike"].map((s, i) => `<li>${offer(s, i + 1)}${offer(`${s}-2`, i + 5)}</li>`);
    await show(page, `<ul>${items.join("")}</ul>`);
    // Without a card of their own the links have no price, so none is taken.
    expect(await readIn<Found[]>(page, "offers")).toEqual([]);
  });
});

test("the offer's text: without menus, typed values, other forms and similar offers", async ({ page }) => {
  await show(page, `<nav>menu-words $1</nav><form id="whole"><main><div>
    <h1>Red city bike</h1><p>$120</p>
    <p>${"A good bike with a working light. ".repeat(8)}</p>
    <p style="display:none">hidden-words</p>
    <div contenteditable="true">my-draft</div>
    <aside>aside-words</aside>
    <h2>You may also like</h2><p>other-offer $5</p>
    </div></main></form>
    <form><input value="typed-value">form-words</form><footer>footer-words</footer>`);
  const found = await readIn(page, "text");
  expect(found.title).toBe("Red city bike");
  expect(found.text).toContain("A good bike");
  expect(found.text).toContain("$120");
  for (const word of ["menu-words", "hidden-words", "my-draft", "aside-words", "other-offer", "similar", "typed-value", "form-words", "footer-words"]) {
    expect(found.text).not.toContain(word);
  }
});

test("the offer's text is cut at 6,000 characters", async ({ page }) => {
  await show(page, `<title>Desk</title><article>${"word ".repeat(3000)}</article>`);
  const found = await readIn(page, "text");
  expect(found).toMatchObject({ title: "Desk" });
  // One more than is read, so that the panel can say the text was cut.
  expect(found.text).toHaveLength(6001);
});

const SENTENCES = "A good bike with a working light. ".repeat(8);

test("the offer's text: the seller's description beside the price box, without struck prices", async ({ page }) => {
  await show(page, `<main><div><h1>Bike</h1><p>$120</p><p><del>$999</del></p><p style="text-decoration:line-through">$888</p>
    <p>${SENTENCES}</p></div><div><p>seller-words</p></div></main><div>outside-words</div>`);
  const { text } = await readIn(page, "text");
  expect(text).toContain("seller-words");
  for (const word of ["outside-words", "$999", "$888"]) expect(text).not.toContain(word);
});

test("the offer's text: the whole page when the heading's article holds little", async ({ page }) => {
  await show(page, `<article><h1>Bike</h1><p>$120</p></article><div><p>seller-words ${SENTENCES}</p></div><nav>menu-words</nav>`);
  const { text } = await readIn(page, "text");
  expect(text).toContain("seller-words");
  expect(text).not.toContain("menu-words");
});

for (const [name, similar] of [
  ["a plain heading and its list", `<h2>Similar offers</h2><ul><li><h3>other-offer $5</h3></li></ul>`],
  ["a heading wrapped with a link", `<div><h2>Similar offers</h2><a href="/all">See all</a></div><div><a href="/ad/9"><h2>other-offer $5</h2></a></div>`],
  ["a section of its own", `<section><h3 role="heading">More from this seller</h3><div>other-offer $5</div></section>`],
]) {
  test(`the offer's text: similar offers are skipped, before and after, as ${name}`, async ({ page }) => {
    await show(page, `<main><h1>Bike</h1><p>$120</p><div>${similar}</div>
      <h2>Description</h2><p>seller-words ${SENTENCES}</p><div>${similar.replaceAll("other-offer", "late-offer")}</div></main>`);
    const { text } = await readIn(page, "text");
    expect(text).toContain("seller-words");
    for (const word of ["other-offer", "late-offer", "Similar offers", "More from"]) expect(text).not.toContain(word);
  });

  test(`the offer's text: a similar heading does not cut what follows under the next one, as ${name}`, async ({ page }) => {
    await show(page, `<main><h1>Bike</h1><p>$120</p>${similar}<h2>Description</h2><p>seller-words ${SENTENCES}</p></main>`);
    const { text } = await readIn(page, "text");
    expect(text).toContain("seller-words");
    expect(text).not.toContain("other-offer");
  });
}
