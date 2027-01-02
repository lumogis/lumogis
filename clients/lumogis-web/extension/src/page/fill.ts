// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The only two things the extension ever writes into a page: the search field and a price or
// distance filter. Handed to executeScript, so it must stay self-contained (see read.ts).

export type FillKind = "search" | "max_price" | "distance";
/** "wider": the distance filter is set, but to more than was asked for. */
export type FillResult = "submitted" | "set" | "wider" | "no_field" | "refused" | "left_site";

export function fill(kind: FillKind, value: string, host: string): FillResult {
  // The tab may have moved since the run last looked.
  if (location.protocol !== "https:" || location.host !== host) return "left_site";
  const visible = (el: Element): boolean => {
    const rect = el.getBoundingClientRect();
    return (
      rect.width > 0 && rect.height > 0 && rect.right + scrollX > 0 && rect.bottom + scrollY > 0 &&
      getComputedStyle(el).visibility === "visible"
    );
  };
  const labelOf = (el: HTMLInputElement | HTMLSelectElement): string =>
    [
      ...Array.from(el.labels ?? []).map((l) => l.textContent),
      el.getAttribute("aria-label"),
      el.getAttribute("placeholder"),
      el.getAttribute("name"),
      ...(el.getAttribute("aria-labelledby") ?? "").split(" ").map((id) => document.getElementById(id)?.textContent),
    ].map((t) => (t ?? "").trim()).filter(Boolean).join(" | ");

  // A form is only sent when it can be nothing but a search or a filter.
  const harmless = (form: HTMLFormElement | null): boolean => {
    if (!form) return true;
    // Read through the prototype and by attribute: a field named "action" or "method" hides those.
    const elements = Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, "elements")!.get!.call(form);
    for (const el of Array.from(elements as HTMLFormControlsCollection)) {
      const type = (el.getAttribute("type") ?? "").toLowerCase();
      const auto = (el.getAttribute("autocomplete") ?? "").toLowerCase();
      if (el.tagName === "TEXTAREA" || ["password", "email", "tel", "file"].includes(type)) return false;
      if (/(^| )(cc-|one-time-code)/.test(auto)) return false;
    }
    const attribute = (name: string): string | null => Element.prototype.getAttribute.call(form, name);
    if ((attribute("method") ?? "get").toLowerCase() !== "get") return false;
    try {
      return new URL(attribute("action") || location.href, document.baseURI).origin === location.origin;
    } catch {
      return false;
    }
  };
  // A field or form that bids, buys, pays or writes to someone is never written into.
  const TRADE =
    /^(bids?|bidding|maxbid|bidamount|(höchst|maximal|max|mindest)?gebote?|bieten|buy|kaufen|pay|payment|bezahlen|checkout|send|senden|messages?|nachricht(en)?)$/;
  // A filter's form must not look as if it wrote something either.
  const WRITES =
    /^(save|alert|subscribe|publish|post|sell|order|book|reserve|speichern|verkaufen|bestellen|buchen|reservieren|inserieren|abonnieren)$/;
  const trade = (text: string, offer: boolean): boolean =>
    text.replace(/(\p{Ll})(\p{Lu})/gu, "$1 $2").toLowerCase().replace(/check[ -]out/g, "checkout").replace(/post[ -]?codes?|sort[ _-]order/g, "").split(/[^\p{L}]+/u)
      .some((word) => TRADE.test(word) || (offer && word === "offer") || (kind !== "search" && WRITES.test(word)));
  const BUTTONS = "button, input[type=submit], input[type=button], input[type=image], [role=button]";
  // Through the prototype: a field's name can hide a form's own method.
  const buttonsIn = (root: Element): Element[] => Array.from(Element.prototype.querySelectorAll.call(root, BUTTONS));
  // The form's buttons, or without a form those of the nearest box that has any.
  const buttonsOf = (field: HTMLInputElement | HTMLSelectElement): Element[] => {
    if (field.form) {
      const elements = Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, "elements")!.get!.call(field.form);
      return [...buttonsIn(field.form), ...Array.from(elements as HTMLFormControlsCollection).filter((e) => e.matches(BUTTONS))];
    }
    let at = field.parentElement;
    for (let i = 0; at && i < 4; i++, at = at.parentElement) {
      const found = buttonsIn(at);
      if (found.length) return found;
    }
    return [];
  };
  const trades = (field: HTMLInputElement | HTMLSelectElement): boolean => {
    const form = field.form;
    const formNames = form ? ["name", "id", "aria-label"].map((n) => Element.prototype.getAttribute.call(form, n)) : [];
    // "What do you want to buy?" is a search box's question, and a search box without a form may
    // stand beside a "Messages" button.
    const search = kind === "search";
    const label = `${labelOf(field)} | ${field.id}`;
    return (
      trade(search ? label.replace(/\b(buy|kaufen)\b/gi, "") : label, true) || trade(formNames.join(" | "), false) ||
      (search && !form ? [] : buttonsOf(field)).some((b) =>
        trade([b.textContent, ...["value", "aria-label", "title", "alt"].map((n) => b.getAttribute(n))].join(" | "), true),
      )
    );
  };

  // "Max" or "to" alone names a price only when what stands around the field says so.
  const underPrice = (field: Element): boolean => {
    const price = /price|preis/i;
    if (price.test(field.closest("fieldset")?.querySelector("legend")?.textContent ?? "")) return true;
    const group = field.closest("[role=group]");
    const ids = (group?.getAttribute("aria-labelledby") ?? "").split(" ");
    const names = [group?.getAttribute("aria-label"), ...ids.map((id) => document.getElementById(id)?.textContent)];
    if (price.test(names.join(" "))) return true;
    let at: Element | null = field;
    for (let i = 0; at && i < 3; i++, at = at.parentElement) {
      for (let before = at.previousElementSibling; before; before = before.previousElementSibling) {
        if (before.matches("h1, h2, h3, h4, h5, h6, [role=heading]")) return price.test(before.textContent ?? "");
      }
    }
    return false;
  };

  const announce = (el: Element, names: string[]): void => {
    for (const name of names) el.dispatchEvent(new Event(name, { bubbles: true }));
  };
  const type = (input: HTMLInputElement, text: string): void => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, text);
    announce(input, ["input", "change"]);
  };
  const enter = (input: HTMLInputElement): void => {
    if (input.form) {
      HTMLFormElement.prototype.requestSubmit.call(input.form);
      return;
    }
    for (const name of ["keydown", "keypress", "keyup"]) {
      input.dispatchEvent(
        new KeyboardEvent(name, { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }),
      );
    }
  };

  const inputs = Array.from(document.querySelectorAll("input")).filter((i) => visible(i) && !i.disabled && !i.readOnly);
  const textual = (i: HTMLInputElement): boolean => ["text", "search", "number"].includes(i.type);

  if (kind === "search") {
    const field =
      inputs.find((i) => i.type === "search") ??
      inputs.find((i) => textual(i) && i.getAttribute("role") === "searchbox") ??
      inputs.find(
        (i) => textual(i) && (/search|suche|keyword/i.test(labelOf(i)) || /^(q|query)$/i.test(i.name)),
      );
    if (!field) return "no_field";
    if (!harmless(field.form) || trades(field)) return "refused";
    type(field, value);
    enter(field);
    return "submitted";
  }

  if (kind === "max_price") {
    const field = inputs.find((i) => {
      const label = labelOf(i);
      if (!textual(i) || /min|dist|radius|umkreis/i.test(label)) return false;
      if (/max(imum|imal)?[\s._()-]*(price|preis)|(price|preis)[\s._()-]*(to|max|bis)(?![a-z])|höchstpreis/i.test(label)) return true;
      return /(^|\| )(max(imum)?|to|bis)\s*:?( \||$)/i.test(label) && underPrice(i);
    });
    if (!field) return "no_field";
    if (!harmless(field.form) || trades(field)) return "refused";
    type(field, value);
    enter(field);
    return "set";
  }

  const distance = /distance|radius|umkreis|entfernung/i;
  const wanted = Number(value);
  const KM = /(?<!\p{L})(km|kms|kilomet(er|re)s?)(?!\p{L})/iu;
  const MILES = /(?<!\p{L})(mi|miles?|meilen?)(?!\p{L})/iu;
  // What the field, its legend and its group say, without the options a wrapping label repeats.
  const around = (field: HTMLSelectElement | HTMLInputElement): string => {
    const options = field instanceof HTMLSelectElement ? (field.textContent ?? "").trim() : "";
    const group = field.closest("[role=group], [role=radiogroup]");
    const ids = (group?.getAttribute("aria-labelledby") ?? "").split(" ");
    return [
      options ? labelOf(field).replace(options, " ") : labelOf(field),
      field.closest("fieldset")?.querySelector("legend")?.textContent,
      group?.getAttribute("aria-label"),
      ...ids.map((id) => document.getElementById(id)?.textContent),
    ].join(" | ");
  };
  // In km. A unit the choice names itself counts before the one around it.
  const size = (text: string, field: HTMLSelectElement | HTMLInputElement): number => {
    const first = Number(/\d+/.exec(text)?.[0] ?? NaN);
    // "6 miles (10 km)": the number that stands before "km".
    if (KM.test(text)) return Number(/(\d+)\s*(km|kilomet)/i.exec(text)?.[1] ?? first);
    const about = MILES.test(text) ? text : around(field);
    return MILES.test(about) && !KM.test(about) ? first * 1.609 : first;
  };
  const choices: Array<{ size: number; field: HTMLSelectElement | HTMLInputElement; pick: () => void }> = [];
  for (const select of Array.from(document.querySelectorAll("select"))) {
    if (!visible(select) || select.disabled || !distance.test(labelOf(select))) continue;
    for (const option of Array.from(select.options)) {
      choices.push({
        size: size(option.textContent || option.value, select),
        field: select,
        pick: () => {
          select.value = option.value;
          announce(select, ["input", "change"]);
        },
      });
    }
  }
  for (const radio of inputs.filter((i) => i.type === "radio")) {
    const group = radio.closest("fieldset")?.querySelector("legend")?.textContent ?? "";
    if (!distance.test(`${labelOf(radio)} ${group}`)) continue;
    choices.push({
      size: size(radio.labels?.[0]?.textContent || radio.value, radio),
      field: radio,
      pick: () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "checked")!.set!.call(radio, true);
        announce(radio, ["input", "change"]);
      },
    });
  }
  const choice = choices.filter((c) => c.size >= wanted).sort((a, b) => a.size - b.size)[0];
  if (!choice) return "no_field";
  if (!harmless(choice.field.form) || trades(choice.field)) return "refused";
  choice.pick();
  return choice.size > wanted ? "wider" : "set";
}
