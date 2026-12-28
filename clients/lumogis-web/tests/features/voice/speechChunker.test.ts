// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { describe, expect, it } from "vitest";

import { createSpeechChunker } from "@/features/voice/speechChunker";

function run(deltas: string[], max?: number): string[][] {
  const c = createSpeechChunker(max);
  const out = deltas.map((d) => c.push(d));
  out.push(c.flush());
  return out;
}

const flat = (r: string[][]): string[] => r.flat();

describe("createSpeechChunker", () => {
  it("emits a sentence once its end is known, the rest on flush()", () => {
    const r = run(["Hello the", " world. How", " are you?"]);
    expect(r[0]).toEqual([]);
    expect(r[1]).toEqual(["Hello the world."]);
    expect(r[2]).toEqual([]);
    expect(r[3]).toEqual(["How are you?"]);
  });

  it("does not cut a decimal number", () => {
    expect(flat(run(["It weighs 3.5 kg in total today."]))).toEqual(["It weighs 3.5 kg in total today."]);
  });

  it("replaces a fenced code block with one 'Code block.'", () => {
    const out = flat(run(["Here is the script now.\n```py\nprint(1)\nprint(2)\n```\nThat is all."]));
    expect(out).toEqual(["Here is the script now.", "Code block.", "That is all."]);
    expect(flat(run(["```\nonly code\n```"]))).toEqual(["Code block."]);
  });

  it("speaks Markdown without its markers", () => {
    expect(flat(run(["**bold** [link](http://x.test) is here ok."]))).toEqual(["bold link is here ok."]);
  });

  it("cuts a long sentence to pieces of at most 200 characters", () => {
    const long = `${"word ".repeat(90).trim()}.`;
    const out = flat(run([long]));
    expect(out.length).toBeGreaterThan(1);
    expect(out.every((p) => p.length <= 200)).toBe(true);
  });

  it("keeps initials, abbreviations and numbered lines in one sentence", () => {
    expect(flat(run(["Dr. Smith said hi to everyone."]))).toEqual(["Dr. Smith said hi to everyone."]);
    expect(flat(run(["Use e.g. the freezer list please."]))).toEqual(["Use e.g. the freezer list please."]);
    // a numbered list is two short lines: joined for speech, never four pieces ("1", "Peas"…)
    const list = flat(run(["1. Peas\n2. Bread"]));
    expect(list.length).toBeLessThanOrEqual(2);
    expect(list.join(" ")).toContain("Peas");
    expect(list.join(" ")).toContain("Bread");
  });

  it("joins a short sentence to the next one", () => {
    expect(flat(run(["Yes. That is right."]))).toEqual(["Yes. That is right."]);
  });

  it("says 'link' for a bare URL", () => {
    expect(flat(run(["See https://example.com/a?b=1 for more."]))).toEqual(["See link for more."]);
  });
});

describe("createSpeechChunker — the first piece of an answer", () => {
  const words = (s: string): string[] => s.split(/(?<= )/);

  it("cuts at the first comma, and speaks the rest as one sentence", () => {
    const r = run(["Bread is made by mixing flour, water, yeast and a little salt. "]);
    expect(flat(r)).toEqual(["Bread is made by mixing flour,", "water, yeast and a little salt."]);
  });

  it("cuts a long sentence without a comma at a word, before the sentence has ended", () => {
    const long = "The boiler warranty from the installer runs out at the end of next March.";
    const r = run(words(long));
    const early = r.slice(0, -2).flat();
    expect(early).toEqual(["The boiler warranty from the installer"]);
    expect(early[0]!.length).toBeLessThanOrEqual(40);
    expect(flat(r).join(" ")).toBe(long);
  });

  it.each([
    "The freezer list has peas and bread in it today.",
    "Those are now entirely your responsibilities.",
    "Sure thing over there, Tom. Next one is long enough.",
  ])("leaves a short first sentence whole: %s", (text) => {
    expect(flat(run(words(text)))[0]).toBe(text.split(/(?<=\.) /)[0]);
  });

  it("cuts a later sentence too while there is little sound lined up", () => {
    const later = "Then the dough rests, rises and doubles for about an hour in a warm place.";
    expect(flat(run(["Here is how it is done. ", later]))).toEqual([
      "Here is how it is done.",
      "Then the dough rests,",
      "rises and doubles for about an hour in a warm place.",
    ]);
  });

  it.each([
    "It is **really important**, so please do not forget the bread.",
    "Read [the manual](http://x.test/a), it explains all of the settings.",
    "Go to http://x.test/a, then choose the second entry in the list.",
    "You can check here, https://example.org",
    "The page you are after is this: https://example.com/a/very/long/path.",
  ])("does not cut through a marker or before a bare address: %s", (text) => {
    expect(run([text]).flat()).toHaveLength(1);
    expect(run(words(text)).flat()).toHaveLength(1);
  });

  it("counts held words towards the 40 characters", () => {
    const out = flat(run(words("Absolutely. The quick brown fox jumps over the lazy dog and keeps running.")));
    expect(out[0]).toBe("Absolutely. The quick brown fox jumps");
    expect(out[0]!.length).toBeLessThanOrEqual(40);
    expect(flat(run(["Yes. That is right, and there is more to say about it."]))[0]).toBe("Yes. That is right,");
  });

  it.each(["+", "-", "*", ">", ">="])("does not cut before a spaced %s sign, which Markdown would drop", (sign) => {
    const text = `The two bills for the year come to 1250 ${sign} 300 dollars this month.`;
    expect(flat(run([text]))).toEqual([text]);
    expect(flat(run(words(text)))).toEqual([text]);
  });


  it("does not cut inside a number", () => {
    const text = "The car costs about 1,000 dollars and 3.5 cents.";
    expect(flat(run([text]))).toEqual([text]);
  });

  it("speaks a short line before a code block as before", () => {
    expect(flat(run(["Run this:\n```\nls\n```"]))).toEqual(["Code block.", "Run this:"]);
  });
});

describe("createSpeechChunker — the pieces after the first grow", () => {
  const words = (s: string): string[] => s.split(/(?<= )/);
  const SENTENCE =
    "You need flour, water, yeast and salt, then a warm place, a clean cloth, a big bowl, a sharp knife, a hot oven, and about two hours of patience in all.";
  /** The longest piece that is made in time, given the pieces before it. */
  const limitAfter = (before: string[]): number => {
    const sound = before.reduce((n, p) => n + 0.2 + 0.055 * p.length, 0);
    const made = before.slice(1).reduce((n, p) => n + 0.65 + 0.036 * p.length, 0);
    return Math.min(200, Math.max(40, Math.floor((sound - made - 0.65) / 0.036)));
  };

  it.each([
    ["in one go", [SENTENCE]],
    ["word by word", words(SENTENCE)],
  ])("cuts a long sentence into pieces no longer than the sound lined up allows: %s", (_, deltas) => {
    const out = flat(run(deltas));
    expect(out.join(" ")).toBe(SENTENCE);
    expect(out.length).toBeGreaterThan(2);
    expect(out[0]!.length).toBeLessThanOrEqual(40);
    out.slice(1, -1).forEach((p, i) => expect(p.length).toBeLessThanOrEqual(limitAfter(out.slice(0, i + 1))));
    expect(out.every((p) => p.length >= 15)).toBe(true);
  });

  it("speaks a long answer by whole sentences after a few pieces", () => {
    const sentence = "The dough rests, rises and doubles for about an hour in a warm place.";
    const out = flat(run(words(Array(8).fill(sentence).join(" "))));
    expect(out.slice(0, 2)).not.toContain(sentence);
    expect(out.slice(-4)).toEqual(Array(4).fill(sentence));
  });

  it("cuts a long second sentence after a short first one", () => {
    const long =
      "Crack them into a small bowl, whisk them with a fork until no streaks are left, then pour the mixture into the warm pan and stir it very slowly.";
    const out = flat(run(["Sure. Two eggs will do. ", long]));
    expect(out[0]).toBe("Sure. Two eggs will do.");
    expect(out[1]).toBe("Crack them into a small bowl,");
    expect(out.slice(1).join(" ")).toBe(long);
  });

  const OPENER = "Here is how it is done. ";

  it("takes the last comma the limit allows, not the first", () => {
    const later = "First we wait a bit, then we fold it, and after all of that the whole thing goes in the oven.";
    expect(flat(run([OPENER, later]))[1]).toBe("First we wait a bit, then we fold it,");
  });

  it.each([
    "It is **really important**, so please do not forget to bring the bread along.",
    "Read [the manual](http://x.test/a), it explains all of the settings you need.",
    "Everything is written down over here, https://example.org/a/long/path",
    "The two bills of the whole year are 1250 - 300 dollars all told.",
  ])("does not cut a later sentence through a marker or before an address: %s", (later) => {
    expect(flat(run([OPENER, later]))).toHaveLength(2);
    expect(flat(run(words(OPENER + later)))).toHaveLength(2);
  });

  it("breaks a later piece before a phrase, not inside one", () => {
    const later = "Whisk them with a fork until no streaks are left in the bowl.";
    expect(flat(run([OPENER, later]))).toEqual([OPENER.trim(), "Whisk them with a fork", "until no streaks are left in the bowl."]);
    // Too early in the piece: rather a longer one that ends at a word.
    const early = "The big brown eggs for Sundays belong underneath yesterday's homemade sourdough loaves.";
    expect(flat(run([OPENER, early]))[1]).toBe("The big brown eggs for Sundays belong");
  });

  it("starts again at 40 characters with a new answer", () => {
    const first = run(words(Array(5).fill(SENTENCE).join(" ")));
    expect(flat(run(words(SENTENCE)))[0]).toBe(flat(first)[0]);
    expect(flat(run(words(SENTENCE)))[0]!.length).toBeLessThanOrEqual(40);
  });

  it("cuts only the first piece for a voice that makes nothing in advance", () => {
    const c = createSpeechChunker(200, false);
    const out = [...c.push(`${SENTENCE} ${SENTENCE} `), ...c.flush()];
    expect(out).toHaveLength(3);
    expect(out[0]!.length).toBeLessThanOrEqual(40);
    expect(out[2]).toBe(SENTENCE);
  });
});

/** A small seeded random generator (mulberry32), so that every run sees the same answers. */
function seeded(seed: number): (n: number) => number {
  let a = seed;
  return (n) => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return (((t ^ (t >>> 14)) >>> 0) / 4294967296) * n | 0;
  };
}

const WORDS =
  "a the of and it you bread flour water oven warm place about hour freezer list peas warranty boiler installer March before after then because until really carefully together".split(" ");

function answer(rnd: (n: number) => number): string {
  const sentence = (): string => {
    const n = rnd(5) === 0 ? 1 + rnd(3) : 5 + rnd(22); // now and then a very short one
    const ws = Array.from({ length: n }, () => WORDS[rnd(WORDS.length)]!);
    for (let i = 2; i < n - 2; i += 1) if (rnd(8) === 0) ws[i] += ",";
    const s = ws.join(" ");
    return `${s[0]!.toUpperCase()}${s.slice(1)}${".?!"[rnd(8) === 0 ? 1 + rnd(2) : 0]}`;
  };
  return Array.from({ length: 1 + rnd(8) }, sentence).join(" ");
}

/**
 * The longest silence between pieces when all the text is there: the measured times (no
 * reserve), 1.6 times slower to make, one piece made at a time and at most three ahead of the
 * one playing.
 */
function worstGap(pieces: string[]): number {
  const ends: number[] = [];
  let ready = 0;
  let worst = 0;
  pieces.forEach((p, i) => {
    ready = Math.max(ready, ends[i - 4] ?? 0) + 1.6 * (0.35 + 0.02 * p.length);
    const before = ends[i - 1];
    if (before !== undefined) worst = Math.max(worst, ready - before);
    ends.push(Math.max(ready, before ?? 0) + 0.2 + 0.055 * p.length);
  });
  return worst;
}

describe("createSpeechChunker — no silence between the pieces", () => {
  it("keeps the words and leaves next to no gap over 500 generated answers", () => {
    const gaps: number[] = [];
    for (let seed = 1; seed <= 500; seed += 1) {
      const rnd = seeded(seed);
      const text = answer(rnd);
      const deltas: string[] = [];
      for (let at = 0; at < text.length; ) {
        const n = 1 + rnd(12);
        deltas.push(text.slice(at, at + n));
        at += n;
      }
      const pieces = flat(run(deltas));
      expect(pieces.join(" ")).toBe(text);
      gaps.push(worstGap(flat(run([text]))));
    }
    gaps.sort((a, b) => a - b);
    expect(gaps[250]).toBe(0);
    expect(gaps[399]).toBeLessThanOrEqual(0.3);
    // The rest: a very short opener before a sentence of 40 to 55 characters.
    expect(gaps[499]).toBeLessThanOrEqual(1.2);
  });
});
