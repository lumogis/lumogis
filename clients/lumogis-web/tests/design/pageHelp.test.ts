// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — every routed page has an (i) with a docs link. Reads the real routes in
// src/App.tsx, resolves each page component to its file and checks the file renders a
// <PageHeader (whose `docs` prop is required, so tsc enforces the link) or an <InfoTip
// with `docs=`. A page added to App.tsx without either fails here.

import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { SRC_DIR, stripComments } from "../helpers/sourceFiles";

/** Routes that render no page of their own (DocumentChatRedirect: a redirect into /chat, LUM-1030). */
const NOT_PAGES = new Set([
  "Navigate",
  "LegacyRedirect",
  "DocumentChatRedirect",
  "SettingsLayout",
  "SettingsIndex",
  "RequireAuth",
]);
/** Routes outside the app shell: they render an AuthCard, not a PageHeader. */
const SIGNED_OUT_PAGES = new Set([
  "InviteRedemptionPage",
  "ForgotPasswordPage",
  "ResetPasswordPage",
  "SetupPage",
]);
/** Pages exempt from the strict PageHeader rule below, each with the reason. */
const NO_PAGE_HEADER: Record<string, string> = {
  ChatPage: "centred home hero; an open chat's title is a toolbar h2 (LUM-1015)",
  ProjectPage: "a chat-style page under /chat/ whose title is the editable project name; it has the (i) with the chat docs link (LUM-1040)",
  NoteEditorPage: "a full-screen note with its own top bar (Back, status, menu); /capture, its grid, has the page header (LUM-977)",
};
/** Components whose (i) lives in a neighbouring file. */
const ALSO_READ: Record<string, string[]> = {
  ChatPage: ["features/chat/ChatHome.tsx"],
  NoteEditorPage: ["features/capture/NoteEditor.tsx"],
};

/** The page components App.tsx routes to, with the file each is imported from. */
export function routedPages(appSource: string): Array<{ name: string; file: string }> {
  const names = new Set<string>();
  // Only JSX comments are dropped: stripComments() would read `path="/*"` as a block start.
  const jsx = appSource.replace(/\{\/\*[\s\S]*?\*\/\}/g, "");
  for (const m of jsx.matchAll(/element=\{\s*<([A-Z][A-Za-z0-9]*)/g)) {
    names.add(m[1]!);
  }
  const out: Array<{ name: string; file: string }> = [];
  for (const name of names) {
    if (NOT_PAGES.has(name) || SIGNED_OUT_PAGES.has(name)) continue;
    const imp = appSource.match(new RegExp(`import\\s*\\{[^}]*\\b${name}\\b[^}]*\\}\\s*from\\s*"([^"]+)"`));
    if (!imp) throw new Error(`App.tsx routes to ${name} but does not import it`);
    out.push({ name, file: imp[1]! });
  }
  return out;
}

function resolveSource(spec: string): string {
  const base = path.resolve(SRC_DIR, spec);
  for (const candidate of [`${base}.tsx`, `${base}.ts`, path.join(base, "index.tsx")]) {
    if (existsSync(candidate)) return candidate;
  }
  throw new Error(`cannot resolve ${spec}`);
}

/** True when the source renders a PageHeader, or an InfoTip that carries `docs=`. */
export function hasPageHelp(source: string): boolean {
  const text = stripComments(source);
  return /<PageHeader[\s>]/.test(text) || /<InfoTip\b[^>]*\bdocs=/.test(text);
}

/** True when the source renders a PageHeader (an InfoTip alone does not count). */
export function rendersPageHeader(source: string): boolean {
  return /<PageHeader[\s>]/.test(stripComments(source));
}

describe("every routed page renders a PageHeader (LUM-1016)", () => {
  const app = readFileSync(path.join(SRC_DIR, "App.tsx"), "utf8");
  // A source check: it proves the page's file contains a <PageHeader, not that every
  // branch renders one. The phone sweep's per-page h1 assertion is the runtime check.
  it.each(routedPages(app).filter((p) => !(p.name in NO_PAGE_HEADER)).map((p) => [p.name, p.file] as const))(
    "%s",
    (name, spec) => {
      const files = [resolveSource(spec), ...(ALSO_READ[name] ?? []).map((f) => path.join(SRC_DIR, f))];
      expect(
        files.some((f) => rendersPageHeader(readFileSync(f, "utf8"))),
        `${name} (${spec}) renders no <PageHeader>`,
      ).toBe(true);
    },
  );

  it("can fail: an InfoTip alone, or a comment, is not a PageHeader", () => {
    expect(rendersPageHeader("<InfoTip about='x' docs={d}>t</InfoTip>")).toBe(false);
    expect(rendersPageHeader("// <PageHeader title='x' />\nexport const A = 1;")).toBe(false);
    expect(rendersPageHeader("<PageHeader title='x' docs='y' />")).toBe(true);
  });

  it("the exemptions are real routed pages, with a reason", () => {
    const names = routedPages(app).map((p) => p.name);
    for (const [name, reason] of Object.entries(NO_PAGE_HEADER)) {
      expect(names).toContain(name);
      expect(reason.length).toBeGreaterThan(10);
    }
  });
});

describe("every routed page has an (i) with a docs link", () => {
  const app = readFileSync(path.join(SRC_DIR, "App.tsx"), "utf8");
  const pages = routedPages(app);

  it("finds the routed pages (so the test is not vacuous)", () => {
    const names = pages.map((p) => p.name);
    for (const expected of ["ChatPage", "SearchPage", "DocumentsPage", "EntityDetailPage", "SettingsPage"]) {
      expect(names).toContain(expected);
    }
    expect(pages.length).toBeGreaterThanOrEqual(12);
  });

  it.each(pages.map((p) => [p.name, p.file] as const))("%s", (name, spec) => {
    const files = [resolveSource(spec), ...(ALSO_READ[name] ?? []).map((f) => path.join(SRC_DIR, f))];
    const found = files.some((f) => hasPageHelp(readFileSync(f, "utf8")));
    expect(found, `${name} (${spec}) renders neither a <PageHeader> nor an <InfoTip docs=…>`).toBe(true);
  });

  it("can fail: a page with neither is caught", () => {
    expect(hasPageHelp("export function P() { return <section><h1>Hi</h1></section>; }")).toBe(false);
    expect(hasPageHelp("export function P() { return <InfoTip about='x'>t</InfoTip>; }")).toBe(false);
    expect(hasPageHelp("export function P() { return <PageHeader title='x' docs='y' />; }")).toBe(true);
    expect(hasPageHelp("<InfoTip about='x' docs={d}>t</InfoTip>")).toBe(true);
    // a comment is not a page header
    expect(hasPageHelp("// <PageHeader title='x' />\nexport const A = 1;")).toBe(false);
  });
});
