// @vitest-environment node
// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The locks that are about what the extension may never hold.

import { readdirSync, readFileSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const root = fileURLToPath(new URL("../../extension/", import.meta.url));
const sources = readdirSync(root, { recursive: true, encoding: "utf8" })
  .filter((name) => statSync(root + name).isFile())
  .map((name) => [name, readFileSync(root + name, "utf8")] as const);
const FORBIDDEN = [/\.click\s*\(/, /\bdebugger\b/, /\beval\s*\(/, /new Function\b/, /innerHTML|outerHTML|insertAdjacentHTML|dangerouslySetInnerHTML/, /navigator\.webdriver/, /Math\.random/];

describe("the extension's source", () => {
  it.each(FORBIDDEN)("holds no %s", (pattern) => {
    expect(sources.length).toBeGreaterThan(10);
    expect(sources.filter(([, text]) => pattern.test(text)).map(([name]) => name)).toEqual([]);
  });

  it("asks for four permissions and no host of its own", () => {
    const manifest = JSON.parse(readFileSync(`${root}manifest.json`, "utf8"));
    expect(manifest.permissions).toEqual(["sidePanel", "scripting", "storage", "alarms"]);
    expect(manifest.optional_host_permissions).toEqual(["https://*/*", "http://*/*"]);
    for (const key of ["host_permissions", "content_scripts", "externally_connectable", "web_accessible_resources"]) {
      expect(manifest).not.toHaveProperty(key);
    }
  });
});
