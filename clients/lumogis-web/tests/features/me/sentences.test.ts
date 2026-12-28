// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1145 — splitting own words, joining them into cards, and what Save sends.
import { describe, expect, it } from "vitest";

import type { Place } from "../../../src/api/emailOwnWords";
import type { CategoryItem } from "../../../src/api/meEmailLabels";
import {
  addPlaces,
  descriptionOf,
  draftProblem,
  draftRules,
  parseSenders,
  saveBody,
  splitSentences,
  turnedOn,
  type Draft,
} from "../../../src/features/me/sentences";

const cat = (slug: string, label: string, parent = "", extra = {}): CategoryItem => ({
  slug, label, parent, enabled: true, is_custom: false, is_protected: false, sort: 0, hint: "", ...extra,
});
const ITEMS = [
  cat("admin", "Admin"),
  cat("updates", "Updates"),
  cat("school", "School", "admin", { hint: "from a school" }),
  cat("house", "House", "admin", { enabled: false }),
];

const place = (label: string, extra: Partial<Place> = {}): Place => ({
  slug: null, on: true, label, parent: "admin", senders: [], values: [], words: [], about: "", ...extra,
});
const pick = (value: string, kind: "sender" | "domain" = "sender") => ({
  kind, value, name: "Someone", mails: 3,
});
const read = (...places: Place[]): Draft[] => addPlaces([], places, "A sentence", false);

describe("splitSentences", () => {
  it("splits at full stops, semicolons and line ends", () => {
    expect(splitSentences("School goes there. Bills too!\nAnd cars; and pets?")).toEqual([
      "School goes there", "Bills too", "And cars", "and pets",
    ]);
  });

  it("does not split inside an address, a number or after an abbreviation", () => {
    expect(
      splitSentences(
        "Mail from office@school.example.org about 1.5 things from Dr. Weber, St. John, Mr. and Mrs. Li, z.B. Nr. 4 goes to School.",
      ),
    ).toHaveLength(1);
    expect(splitSentences("Rechnungen, z. B. Strom, nach Haus.")).toHaveLength(1);
  });

  it("drops list marks", () => {
    expect(splitSentences("1. Cars to Car.\n2) Dogs to Dog\n- Bills to House\n2. Vet to Dog")).toEqual([
      "Cars to Car", "Dogs to Dog", "Bills to House", "Vet to Dog",
    ]);
    expect(splitSentences("1. Cars to Car. 2. Dogs to Dog.")).toEqual(["Cars to Car", "Dogs to Dog"]);
  });

  it("keeps a number with its word, and abbreviations with their sentence", () => {
    for (const text of [
      "3. Klasse Sachen nach Schule",
      "Alles von der 3. Klasse nach Schule",
      "Mail from Ms. Li and Prof. Weber goes to School",
      "Clubs, e.g. choir, i.e. singing, etc. go to Clubs",
      "Usw. bzw. ca. z.b. d.h. und so nach Haus",
    ]) {
      expect(splitSentences(text)).toEqual([text]);
    }
  });

  it("cuts a very long piece at a comma or space", () => {
    const long = `${"a".repeat(200)}, ${"b ".repeat(100)}`;
    const parts = splitSentences(long);
    expect(parts[0]).toBe("a".repeat(200));
    expect(parts.every((p) => p.length <= 300)).toBe(true);
    expect(parts.join("").replace(/[ ,]/g, "")).toBe(long.replace(/[ ,]/g, ""));
  });
});

describe("parseSenders", () => {
  it("tells addresses, domains and the rest apart", () => {
    expect(parseSenders("A@School.example, @club.example, water.example, the water company")).toEqual({
      sender: ["a@school.example"],
      domain: ["club.example", "water.example"],
      bad: ["the water company"],
    });
  });
});

describe("cards", () => {
  it("joins sentences for the same place, and keeps them as separate rules", () => {
    let drafts = read(place("Club", { values: [pick("a@club.example")], words: ["training"] }));
    drafts = addPlaces(drafts, [place("club", { words: ["match"] })], "Second", false);
    expect(drafts).toHaveLength(1);
    expect(draftRules(drafts[0])).toEqual([
      { sender: ["a@club.example"], subject_contains: ["training"] },
      { subject_contains: ["match"] },
    ]);
  });

  it("makes one rule per kind of address, each with the words", () => {
    const [draft] = read(
      place("Club", {
        values: [pick("a@club.example"), pick("league.example", "domain")],
        words: ["training"],
      }),
    );
    expect(draftRules(draft)).toEqual([
      { sender: ["a@club.example"], subject_contains: ["training"] },
      { sender_domain: ["league.example"], subject_contains: ["training"] },
    ]);
  });

  it("ticks a single pick, none of several, and never widens to the words alone", () => {
    const [one] = read(place("Bills", { senders: [{ said: "water", picks: [pick("water.example", "domain")] }] }));
    expect(draftRules(one)).toEqual([{ sender_domain: ["water.example"] }]);
    const [two] = read(
      place("Bills", {
        senders: [{ said: "energy", picks: [pick("a@x.example"), pick("b@y.example")] }],
        words: ["invoice"],
      }),
    );
    expect(draftRules(two)).toEqual([]);
    expect(descriptionOf(two, ITEMS)).toBe("A sentence");
  });

  it("uses a typed address instead of everyone at the company", () => {
    const [draft] = read(place("Bills", { senders: [{ said: "water", picks: [pick("water.example", "domain")] }] }));
    draft.parts[0].senders[0].typing = true;
    draft.parts[0].senders[0].typed = "billing@water.example, ";
    expect(draftRules(draft)).toEqual([{ sender: ["billing@water.example"] }]);
  });

  it("adds to the description of an existing label and leaves others alone", () => {
    const [draft] = read(place("School", { slug: "school", about: "school trips" }));
    expect(descriptionOf(draft, ITEMS)).toBe("from a school; also: school trips");
    expect(saveBody([draft], ITEMS)).toEqual({
      categories: [{ slug: "school", hint: "from a school; also: school trips" }],
      rules: [],
      places: 1,
    });
    const [plain] = read(place("School", { slug: "school", values: [pick("a@s.example")] }));
    expect(saveBody([plain], ITEMS).categories).toEqual([]);
  });

  it("keeps both descriptions when two cards end up as one label", () => {
    const drafts = read(
      place("School", { slug: "school", about: "trips" }),
      place("Lessons", { about: "music lessons" }),
    );
    drafts[1] = { ...drafts[1], name: "School" };
    expect(saveBody(drafts, ITEMS).categories).toEqual([
      { slug: "school", hint: "from a school; also: trips; music lessons" },
    ]);
  });

  it("gives no description once the senders are chosen, and only one before", () => {
    // The server fills `about` when nobody by that name has written.
    const said = { said: "the plumber", picks: [] };
    let drafts = read(place("Bills", { senders: [said], about: "Bills from the plumber" }));
    expect(descriptionOf(drafts[0], ITEMS)).toBe("Bills from the plumber");
    drafts[0].parts[0].senders[0].typing = true;
    drafts[0].parts[0].senders[0].typed = "joe@pipes.example";
    expect(descriptionOf(drafts[0], ITEMS)).toBeNull();
    // An edited description gets a later sentence's words once.
    drafts = [{ ...drafts[0], edited: "" }];
    drafts = addPlaces(drafts, [place("Bills", { senders: [said], about: "plumbing" })], "x", false);
    expect(drafts[0].edited).toBe("plumbing");
  });

  it("does not replace a label's description when a new card takes its name", () => {
    const [draft] = read(place("Lessons", { about: "music" }));
    const renamed = { ...draft, edited: "piano lessons", name: "School" };
    expect(saveBody([renamed], ITEMS).categories).toEqual([
      { slug: "school", hint: "from a school; also: piano lessons" },
    ]);
    // Changed after the name: it is that label's description now.
    const after = { ...renamed, edited: "only piano", editedFor: "school" };
    expect(descriptionOf(after, ITEMS)).toBe("only piano");
    expect(saveBody([{ ...renamed, edited: "" }], ITEMS).categories).toEqual([]);
  });

  it("sends an emptied description of an existing label, to go back to the built-in words", () => {
    const [draft] = read(place("School", { slug: "school", about: "trips" }));
    expect(saveBody([{ ...draft, edited: " " }], ITEMS)).toEqual({
      categories: [{ slug: "school", hint: "" }],
      rules: [],
      places: 1,
    });
  });

  it("stops one sender going into two labels", () => {
    const at = { kind: "domain" as const, value: "greenhill.example", name: "Greenhill", mails: 2 };
    const two = (a = {}, b = {}) =>
      draftProblem(read(place("Choir", { values: [at], ...a }), place("Dog", { values: [at], ...b })), ITEMS);
    expect(two()).toBe("Greenhill is in two labels. Untick it in one of them.");
    // With different words they are two rules.
    expect(two({ words: ["song"] }, { words: ["vet"] })).toBeNull();
    expect(two({ words: ["Song"] }, { words: ["song"] })).toBe(
      "Greenhill is in two labels. Untick it in one of them.",
    );
    expect(two({ values: [], words: ["song"] }, { values: [], words: ["song"] })).toBe(
      "Two labels use the same words: song. Remove one of them.",
    );
  });

  it("asks for different names for two new labels", () => {
    const drafts = read(place("Choir"), place("Dog"));
    expect(draftProblem(drafts, ITEMS)).toBeNull();
    drafts[1] = { ...drafts[1], name: "choir " };
    expect(draftProblem(drafts, ITEMS)).toBe("Two new labels are called choir. Give them different names.");
  });

  it("turns a switched-off label and its category on", () => {
    const items = [...ITEMS, cat("garage", "Garage", "house", { enabled: false })];
    const [draft] = read(place("Garage", { slug: "garage", on: false, parent: "house" }));
    expect(turnedOn(draft, items).map((c) => c.slug)).toEqual(["house", "garage"]);
    expect(saveBody([draft], items).categories).toEqual([
      { slug: "house", enabled: true },
      { slug: "garage", enabled: true },
    ]);
  });

  it("makes internal names that don't clash, and reuses a label with the same name", () => {
    const drafts = read(place("School!", { parent: "updates" }), place("School?"));
    expect(saveBody(drafts, ITEMS).categories.map((c) => c.slug)).toEqual(["school_2", "school_3"]);
    drafts[0] = { ...drafts[0], name: "school" };
    drafts[1] = { ...drafts[1], name: "Car" };
    expect(saveBody(drafts, ITEMS).categories).toEqual([{ slug: "car", label: "Car", parent: "admin" }]);
  });
});
