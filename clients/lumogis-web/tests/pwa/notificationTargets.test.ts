// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * Every address Core puts on a notification must survive the service worker's click
 * filter and open a real page. Reads the orchestrator source, so a new address can't
 * be added without this app knowing it.
 */
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { entryBySlug } from "../../src/features/settings/settingsNav";
import { sanitizeNotificationClickUrl } from "../../src/pwa/swPush";

const CORE = path.resolve(__dirname, "../../../../orchestrator");

/** Expressions the source alone can't resolve, with sample addresses. */
const SAMPLES: Record<string, string[]> = {
  'f"/speaker/{request_id}"': ["/speaker/3f2b8c1e-9a4d-4e7b-8f10-2c6d5a9b1e04"],
  target: ["/settings/online?week=1", "/settings/online?week=1&tz=UTC"],
  // The morning message (Today), or the email page when mail is its only reason.
  "message.target_path": ["/today", "/email"],
};

function pythonFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = path.join(dir, e.name);
    if (e.isDirectory()) {
      return e.name === "tests" || e.name.startsWith(".") ? [] : pythonFiles(full);
    }
    return e.name.endsWith(".py") ? [full] : [];
  });
}

/** The expression starting at `from`: up to a comma, closing bracket or line end outside it. */
function expressionAt(source: string, from: number): string {
  let depth = 0;
  let quote = "";
  let i = from;
  for (; i < source.length; i++) {
    const c = source[i]!;
    if (quote) {
      if (c === quote) quote = "";
    } else if (c === '"' || c === "'") quote = c;
    else if ("([{".includes(c)) depth++;
    else if (depth > 0 && ")]}".includes(c)) depth--;
    else if (depth === 0 && ",)]}\n#".includes(c)) break;
  }
  return source.slice(from, i).trim();
}

const SOURCES = pythonFiles(CORE).map((file) => ({ file, text: readFileSync(file, "utf8") }));

function addressesOf(expression: string): string[] | undefined {
  const literal = /^"([^"{}]*)"$/u.exec(expression);
  if (literal) return [literal[1]!];
  if (/\.get\("target_path", "\/email"\)$/u.test(expression)) return ["/email"];
  if (/^[A-Z][A-Z0-9_]*$/u.test(expression)) {
    const constant = new RegExp(`^${expression} = "([^"]*)"`, "mu");
    for (const { text } of SOURCES) {
      const found = constant.exec(text);
      if (found) return [found[1]!];
    }
  }
  return SAMPLES[expression];
}

function expressions(): { where: string; expression: string }[] {
  return SOURCES.flatMap(({ file, text }) => {
    const where = path.relative(CORE, file);
    const keys = [...text.matchAll(/"target_path":\s*/gu)];
    if (where === path.join("services", "webpush.py")) {
      keys.push(...text.matchAll(/\burl=(?="\/)/gu));
    }
    return keys.map((m) => ({ where, expression: expressionAt(text, m.index + m[0].length) }));
  });
}

const APP = readFileSync(path.resolve(__dirname, "../../src/App.tsx"), "utf8");
const ROUTES = [...APP.matchAll(/<Route\s+path="(\/[^"*]*)"/gu)].map(
  (m) => new RegExp(`^${m[1]!.replace(/\/:\w+\?/gu, "(?:/[^/]+)?").replace(/:\w+/gu, "[^/]+")}$`, "u"),
);

function opensAPage(address: string): boolean {
  const page = address.split("?", 1)[0]!;
  const setting = /^\/settings\/([^/]+)$/u.exec(page);
  if (setting) return entryBySlug(setting[1]) !== undefined;
  return ROUTES.some((route) => route.test(page));
}

describe("notification addresses Core sends", () => {
  const found = expressions();

  it("finds them", () => {
    expect(found.length).toBeGreaterThanOrEqual(5);
  });

  it("finds the speaker's three addresses", () => {
    const all = found.flatMap(({ expression }) => addressesOf(expression) ?? []);
    expect(all).toEqual(
      expect.arrayContaining([
        expect.stringMatching(/^\/speaker\/[0-9a-f-]{36}$/u),
        "/settings/speakers",
        "/settings/home-assistant",
      ]),
    );
  });

  it.each(found)("$where: $expression opens its page", ({ where, expression }) => {
    const addresses = addressesOf(expression);
    expect(
      addresses,
      `${where} sends a notification address this test can't read: ${expression}. ` +
        "Add it to SAMPLES with an example address, and allow that address in src/pwa/swPush.ts.",
    ).toBeDefined();
    for (const address of addresses!) {
      expect(sanitizeNotificationClickUrl(address), address).toBe(address);
      expect(opensAPage(address), `no page for ${address}`).toBe(true);
    }
  });
});
