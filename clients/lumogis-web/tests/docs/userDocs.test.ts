// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1010 — keeps the household docs true to Lumogis Web.
//
// Reads the real Settings list (settingsNav.ts) and the real docs and fails when a doc
// names a Settings page that does not exist, names a developer page without saying how to
// show it, uses a retired name, links a missing file or heading, or when an in-app doc link
// (src/copy/docLinks.ts) points at a file or heading that is not in this repo.
//
// A Settings rename must update the docs in the same change. A rename that keeps the old
// address adds it to `redirectsFrom`, which bans it in the docs as well.

import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it } from "vitest";

import * as docLinks from "../../src/copy/docLinks";
import { DOCS_BASE, docUrl } from "../../src/copy/docLinks";
import { GROUPS, SETTINGS, oldAddressPaths } from "../../src/features/settings/settingsNav";
import { SRC_DIR, stripComments, walkSourceFiles } from "../helpers/sourceFiles";
import {
  anchorsOf,
  bannedFindings,
  developerNoteFindings,
  formatFindings,
  githubSlug,
  inAppLinkFindings,
  menuPathFindings,
  oldAddressRule,
  relativeLinks,
  resolveRepoPath,
  type Finding,
  type NavShape,
} from "./userDocsCheck";

const REPO = path.resolve(__dirname, "../../../..");

/** Pages a household reads. Add a new user page here, or its menu paths go unchecked. */
const HOUSEHOLD_DOCS = [
  "README.md",
  "TELEMETRY.md",
  "docs/help.md",
  "docs/deployment/quickstart.md",
  "docs/deployment/remote-access.md",
  "docs/deployment/upgrading.md",
  "docs/guides/troubleshooting.md",
  "docs/guides/backup-restore.md",
  "docs/guides/connector-credentials.md",
  "docs/guides/what-lumogis-knows.md",
  "docs/guides/gpu-setup.md",
];
/** Also checked for menu paths, the developer-tools note and "Admin →" (D5); it may name LibreChat, the dashboard and old routes. Its relative links are not checked (the link check is household docs only). */
const MENU_ONLY_DOCS = ["docs/LUMOGIS_REFERENCE_MANUAL.md"];
/** Pages about the Release install, where LibreChat does not exist. */
const RELEASE_PAGES = ["docs/help.md", "docs/guides/troubleshooting.md"];
/** Docker Desktop's own Settings menus, quoted in install steps. Not Lumogis pages. */
const DOCKER_DESKTOP_MENUS = ["Resources", "Advanced", "General"];

const NAV: NavShape = {
  titles: SETTINGS.map((e) => e.title),
  groups: GROUPS.map((g) => ({ title: g.title, pages: SETTINGS.filter((e) => e.group === g.id).map((e) => e.title) })),
};
const DEV_TITLES = SETTINGS.filter((e) => e.audience === "developer").map((e) => e.title);
const DEV_GROUP_TITLE = GROUPS.find((g) => g.id === "developers")!.title;

const readDoc = (rel: string): string => readFileSync(path.join(REPO, rel), "utf8");
const isFile = (rel: string): boolean => existsSync(path.join(REPO, rel)) && statSync(path.join(REPO, rel)).isFile();
const exists = (rel: string): boolean => existsSync(path.join(REPO, rel));
/**
 * Paths the public export leaves out, read from its list when this checkout has one; without it
 * there is nothing extra to leave out. A household doc that links into such a path has a dead
 * link on GitHub, though the file is here: 0.15.0's README linked docs/release/, and only the
 * public CI saw it.
 */
const STRIP_LIST = "scripts/public-export-strip-list.txt";
const STRIPPED: string[] = exists(STRIP_LIST)
  ? readDoc(STRIP_LIST)
      .split("\n")
      .map((l) => l.replace(/#.*/, "").trim())
      .filter(Boolean)
  : [];
const existsInExport = (rel: string): boolean =>
  !STRIPPED.some((s) => rel === s || rel.startsWith(`${s}/`)) && exists(rel);

describe("checker", () => {
  it("githubSlug: simple", () => expect(githubSlug("Sign-in")).toBe("sign-in"));
  it("githubSlug: colon and spaces", () =>
    expect(githubSlug("Lumogis did not start: a data folder does not look right")).toBe(
      "lumogis-did-not-start-a-data-folder-does-not-look-right",
    ));
  it("githubSlug: apostrophe", () => expect(githubSlug("Lumogis Web doesn't open")).toBe("lumogis-web-doesnt-open"));
  it("githubSlug: code and em dash", () =>
    expect(githubSlug("`ping()` failure on startup — Qdrant or Postgres unreachable")).toBe(
      "ping-failure-on-startup--qdrant-or-postgres-unreachable",
    ));
  it("githubSlug: parentheses", () => expect(githubSlug("A bigger chat model (optional)")).toBe("a-bigger-chat-model-optional"));
  it("githubSlug: link and bold", () =>
    expect(githubSlug("**Turn on** the [knowledge graph](x.md)")).toBe("turn-on-the-knowledge-graph"));

  it("anchorsOf: duplicates", () => {
    const a = anchorsOf("## Fix\n\ntext\n\n## Fix\n");
    expect(a.has("fix")).toBe(true);
    expect(a.has("fix-1")).toBe(true);
  });
  it("anchorsOf: fenced headings ignored", () => {
    expect(anchorsOf("```\n# not a heading\n```").has("not-a-heading")).toBe(false);
  });
  it("anchorsOf: html id", () => {
    expect(anchorsOf('<a id="turn-on-sign-in"></a>\n').has("turn-on-sign-in")).toBe(true);
  });

  const menu = (md: string) => menuPathFindings("x.md", md, NAV, DOCKER_DESKTOP_MENUS);
  it("menuPath: valid page", () => expect(menu(`**Settings → ${NAV.titles[0]}**`)).toEqual([]));
  it("menuPath: group then page", () => expect(menu("Settings → Advanced → Knowledge graph")).toEqual([]));
  it("menuPath: Docker menu", () => expect(menu("**Settings → Resources**")).toEqual([]));
  it("menuPath: page followed by words", () => expect(menu("Settings → Knowledge graph tells you")).toEqual([]));
  it("menuPath: unknown page", () => {
    const f = menu("one\ntwo\nSettings → Models");
    expect(f).toHaveLength(1);
    expect(f[0].line).toBe(3);
    expect(f[0].message).toContain("Settings → Models");
    expect(f[0].message).toContain("closest:");
  });
  it("menuPath: prefix is not a title", () => expect(menu(`Settings → ${NAV.titles[0]}zz`)).toHaveLength(1));
  it("menuPath: Docker menu name does not excuse a Lumogis group path", () =>
    expect(menu("Settings → Household → Nonexistent")).toHaveLength(1));
  it("menuPath: ascii arrow", () => expect(menu("Settings -> Models")).toHaveLength(1));
  it("menuPath: wrapped title", () => expect(menu("Settings → Health and\nbackups")).toEqual([]));

  const dev = (md: string) => developerNoteFindings("x.md", md, DEV_TITLES, DEV_GROUP_TITLE);
  it("devNote: missing", () => expect(dev("Open Settings → Diagnostics.")).toHaveLength(1));
  it("devNote: same paragraph", () => expect(dev("Turn on Show developer tools, then Settings → Diagnostics.")).toEqual([]));
  it("devNote: other paragraph does not count", () =>
    expect(dev("Turn on **Show developer tools**.\n\nThen open Settings → Diagnostics.")).toHaveLength(1));
  it("devNote: a note in one bullet does not cover the next", () =>
    expect(dev("- Turn on Show developer tools\n- Open Settings → Diagnostics")).toHaveLength(1));
  it("devNote: group form", () => expect(dev("Open Settings → For developers → Diagnostics.")).toHaveLength(1));

  it("oldAddress: route caught", () => {
    const re = oldAddressRule(SETTINGS.flatMap((e) => oldAddressPaths(e)));
    expect("`/admin/privacy-mode`".match(re)).not.toBeNull();
  });
  it("oldAddress: API path ignored", () => {
    const re = oldAddressRule(SETTINGS.flatMap((e) => oldAddressPaths(e)));
    expect("POST /api/v1/me/export".match(re)).toBeNull();
  });
  it("banned: container name", () => {
    const re = /\blumogis[-_][a-z0-9_-]+[-_]\d+\b/;
    expect("docker exec lumogis-ollama-1 ollama pull").toMatch(re);
    expect("lumogis_lumogis_stt_models").not.toMatch(re);
  });

  it("relativeLinks: skips external", () => {
    const links = relativeLinks("[a](https://x) [b](../x.md#y) [c](mailto:z)");
    expect(links.map((l) => l.target)).toEqual(["../x.md#y"]);
  });

  it("resolveRepoPath: export-provided", () => {
    const known = (p: string) => p === "docs/public-export/EVALUATION.md";
    expect(resolveRepoPath("EVALUATION.md", known)).toBe("docs/public-export/EVALUATION.md");
    expect(resolveRepoPath("NOPE.md", known)).toBeNull();
  });

  const inApp = (files: Array<{ path: string; text: string }>, exp: Record<string, unknown> = {}) =>
    inAppLinkFindings(files, exp, DOCS_BASE);
  it("inAppLinks: literal outside module", () => {
    const r = inApp([{ path: "src/x.tsx", text: 'const u = "https://github.com/lumogis/lumogis/blob/main/docs/a.md";' }]);
    expect(r.findings).toHaveLength(1);
    expect(r.findings[0].file).toBe("src/x.tsx");
  });
  it("inAppLinks: docUrl call collected", () => {
    const r = inApp([{ path: "src/y.tsx", text: 'docUrl("docs/a.md", "b")' }]);
    expect(r.findings).toEqual([]);
    expect(r.links).toEqual([{ from: "src/y.tsx", path: "docs/a.md", anchor: "b" }]);
  });
  it("inAppLinks: non-literal arg", () => {
    expect(inApp([{ path: "src/y.tsx", text: "docUrl(path)" }]).findings).toHaveLength(1);
  });
  it("inAppLinks: declaration and comments ignored", () => {
    const text = stripComments(readFileSync(path.join(SRC_DIR, "copy/docLinks.ts"), "utf8"));
    const r = inApp([{ path: "src/copy/docLinks.ts", text }]);
    expect(r.findings).toEqual([]);
    expect(r.links).toHaveLength(5);
  });
  it("inAppLinks: base itself is not a link", () => {
    const r = inApp([], { DOCS_BASE, X: `${DOCS_BASE}docs/a.md` });
    expect(r.links.map((l) => l.path)).toEqual(["docs/a.md"]);
  });

  it("docUrl: builds", () => expect(docUrl("docs/help.md")).toBe(`${DOCS_BASE}docs/help.md`));
  it("docUrl: refuses", () => {
    expect(() => docUrl("/docs/x.md")).toThrow(/docUrl: bad/);
    expect(() => docUrl("docs/../x.md")).toThrow(/docUrl: bad/);
    expect(() => docUrl("docs/x.md#a")).toThrow(/docUrl: bad/);
    expect(() => docUrl("docs/x.md", "#a")).toThrow(/docUrl: bad/);
    expect(() => docUrl("docs/x.md", "Sign-In")).toThrow(/docUrl: bad/);
  });
  it("docLinks: values unchanged", () => {
    const base = "https://github.com/lumogis/lumogis/blob/main/docs/deployment/";
    expect(docLinks.SIGN_IN_DOC_URL).toBe(`${base}quickstart.md#sign-in`);
    expect(docLinks.KG_DOCS_URL).toBe(`${base}quickstart.md#turn-on-the-knowledge-graph`);
    expect(docLinks.SECURE_ADDRESS_DOCS_URL).toBe(`${base}remote-access.md#secure-address-at-home`);
  });
});

describe("household docs and in-app links", () => {
  const ALL = [...HOUSEHOLD_DOCS, ...MENU_ONLY_DOCS];
  const text = new Map<string, string>();
  beforeAll(() => {
    for (const rel of ALL) if (isFile(rel)) text.set(rel, readDoc(rel));
  });
  const present = (docs: string[]) => docs.filter((d) => text.has(d));
  const collect = (docs: string[], check: (file: string, md: string) => Finding[]): Finding[] =>
    present(docs).flatMap((d) => check(d, text.get(d)!));

  it("every listed doc exists", () => {
    expect(ALL.filter((d) => !isFile(d))).toEqual([]);
  });

  it("every deployment page is listed", () => {
    const pages = readdirSync(path.join(REPO, "docs/deployment"))
      .filter((n) => n.endsWith(".md"))
      .map((n) => `docs/deployment/${n}`);
    expect(pages.filter((p) => !HOUSEHOLD_DOCS.includes(p))).toEqual([]);
  });

  it("menu paths name real Settings pages", () => {
    const findings = collect(ALL, (f, md) => menuPathFindings(f, md, NAV, DOCKER_DESKTOP_MENUS));
    expect(findings, formatFindings(findings)).toEqual([]);
  });

  it("developer pages mention Show developer tools", () => {
    const findings = collect(ALL, (f, md) => developerNoteFindings(f, md, DEV_TITLES, DEV_GROUP_TITLE));
    expect(findings, formatFindings(findings)).toEqual([]);
  });

  it("no retired names", () => {
    const adminArrow = { name: "retired menu 'Admin →'", re: /\bAdmin\s*(?:→|->)/ };
    const household = [
      adminArrow,
      { name: "retired page 'System status'", re: /System status/ },
      { name: "retired dashboard", re: /localhost:8000\/dashboard/ },
      { name: "compose container name (use `docker compose exec <service>`)", re: /\blumogis[-_][a-z0-9_-]+[-_]\d+\b/ },
      { name: "old Web address (use the Settings page name)", re: oldAddressRule(SETTINGS.flatMap((e) => oldAddressPaths(e))) },
    ];
    const findings = [
      ...collect(HOUSEHOLD_DOCS, (f, md) => bannedFindings(f, md, household)),
      ...collect(MENU_ONLY_DOCS, (f, md) => bannedFindings(f, md, [adminArrow])),
      ...collect(RELEASE_PAGES, (f, md) => bannedFindings(f, md, [{ name: "LibreChat (not in the Release install)", re: /LibreChat/ }])),
    ];
    expect(findings, formatFindings(findings)).toEqual([]);
  });

  describe("in-app doc links", () => {
    const srcFiles = walkSourceFiles(SRC_DIR).map((f) => ({
      path: `src/${path.relative(SRC_DIR, f).split(path.sep).join("/")}`,
      text: stripComments(readFileSync(f, "utf8")),
    }));
    const { links, findings } = inAppLinkFindings(srcFiles, docLinks, DOCS_BASE);

    it("are built with docUrl() from string literals", () => {
      expect(findings, formatFindings(findings)).toEqual([]);
    });

    it("resolve to a file and heading in this repo", () => {
      expect(links.length).toBeGreaterThanOrEqual(5);
      const problems: string[] = [];
      for (const l of links) {
        const real = resolveRepoPath(l.path, isFile);
        if (!real) {
          problems.push(`${l.from}: ${l.path} is not a file in this repo`);
        } else if (l.anchor) {
          const anchors = anchorsOf(readDoc(real));
          if (!anchors.has(l.anchor)) {
            problems.push(`${l.from}: ${l.path} has no heading "#${l.anchor}"; it has: ${[...anchors].join(", ")}`);
          }
        }
      }
      expect(problems, problems.join("\n")).toEqual([]);
    });

    it("HELP_START_URL and REMOTE_ACCESS_DOC_URL targets", () => {
      expect(docLinks.HELP_START_URL.endsWith("docs/help.md")).toBe(true);
      expect(docLinks.REMOTE_ACCESS_DOC_URL.endsWith("docs/deployment/remote-access.md")).toBe(true);
    });
  });

  it("relative links in household docs resolve", () => {
    const problems: string[] = [];
    for (const doc of present(HOUSEHOLD_DOCS)) {
      const dir = path.posix.dirname(doc);
      for (const { line, target } of relativeLinks(text.get(doc)!)) {
        const [rawFile, rawAnchor] = target.split("#");
        const file = rawFile.split("?")[0];
        const repoRel = file === "" ? doc : path.posix.normalize(path.posix.join(dir, decodeURIComponent(file))).replace(/\/$/, "");
        const real = resolveRepoPath(repoRel, existsInExport);
        if (!real) {
          problems.push(`${doc}:${line} — ${target} does not exist in the public tree`);
          continue;
        }
        if (rawAnchor && real.endsWith(".md") && isFile(real)) {
          const anchors = anchorsOf(readDoc(real));
          if (!anchors.has(decodeURIComponent(rawAnchor))) problems.push(`${doc}:${line} — ${target} has no such heading`);
        }
      }
    }
    expect(problems, problems.join("\n")).toEqual([]);
  });

  it("troubleshooting has the symptom headings", () => {
    const anchors = anchorsOf(text.get("docs/guides/troubleshooting.md") ?? "");
    const expected = [
      "lumogis-web-doesnt-open",
      "the-first-download-seems-stuck",
      "the-ai-isnt-answering",
      "its-slow",
      "my-phone-cant-reach-lumogis",
      "a-mailbox-doesnt-sync",
      "windows-docker-desktop-or-wsl-problems",
      "advanced",
    ];
    // LUM-970 adds this page and its section together; assert the section whenever the page exists.
    if (SETTINGS.some((e) => e.slug === "data-check")) expected.push("lumogis-did-not-start-a-data-folder-does-not-look-right");
    expect(expected.filter((a) => !anchors.has(a))).toEqual([]);
  });

  it("help.md has the five sections", () => {
    const anchors = anchorsOf(text.get("docs/help.md") ?? "");
    const expected = ["install", "first-steps", "phones-and-other-devices", "backups", "when-something-doesnt-work"];
    expect(expected.filter((a) => !anchors.has(a))).toEqual([]);
  });

  it("connector-credentials no longer needs update", () => {
    const md = text.get("docs/guides/connector-credentials.md") ?? "";
    expect(md).not.toContain("Needs update");
    expect(md).toContain("Settings → Connected services");
  });
});
