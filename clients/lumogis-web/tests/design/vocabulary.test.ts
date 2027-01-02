// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1016 — one vocabulary, no raw server text, one toast path. Source-scanning:
// the strings a person can read are collected from the TypeScript AST
// (`visibleStrings.ts`) and judged by the glossary; `.detail` / `.message` reads of a
// caught error are flagged unless they only compare; `toast` is imported only by the
// feedback module. Each rule has a fixture so it can fail.

import { readFileSync } from "node:fs";
import path from "node:path";

import { describe, expect, it } from "vitest";

import { bannedWords } from "../../src/copy/glossary";
import { SRC_DIR, stripComments, walkSourceFiles } from "../helpers/sourceFiles";
import { RAW_ERROR_ALLOWLIST, VOCABULARY_ALLOWLIST } from "./vocabularyAllowlist";
import {
  fileAudiences,
  rawErrorReads,
  relativeImports,
  settingsAudienceFiles,
  settingsEntryRanges,
  toastImports,
  visibleStrings,
  type Audience,
} from "./visibleStrings";

const NAV_FILE = "features/settings/settingsNav.ts";
const TOAST_IMPORTERS = new Set(["copy/feedback.ts", "components/RouteFlash.tsx", "components/ui/sonner.tsx"]);
// Emptied in Pass 4b: every toast goes through copy/feedback.ts.
const TOAST_ALLOWLIST: string[] = [];
const TRUST_FILES = [
  "copy/errors.ts",
  // LUM-893: the family folder refusals are written for people
  "features/admin/AdminFamilyFolderView.tsx",
  "features/admin/FamilyFolderPicker.tsx",
  "features/admin/AdminSharedItemsView.tsx",
  // un-sharing only: the route answers with a sentence written for people
  "features/chat/ShareConversation.tsx",
  "features/me/MeSharedItemsView.tsx",
];

// ---------------------------------------------------------------------------
// Vocabulary judging (pure, so fixtures can drive it).

export interface VocabHit {
  file: string;
  line: number;
  word: string;
  say: string;
}

export function vocabularyHits(
  files: ReadonlyMap<string, string>,
  navSource: string,
  audiences: ReadonlyMap<string, Audience>,
): VocabHit[] {
  const banned = bannedWords().map((b) => ({ ...b, re: new RegExp(b.re.source, "g") }));
  const ranges = settingsEntryRanges(navSource);
  const hits: VocabHit[] = [];
  for (const [file, source] of files) {
    if (file.startsWith("api/") || file === "copy/glossary.ts") continue;
    const fileAudience: Audience = audiences.get(file) ?? "member";
    if (fileAudience === "developer") continue;
    for (const s of visibleStrings(file, source)) {
      let audience: Audience = fileAudience;
      if (file === NAV_FILE) {
        const entry = ranges.find((r) => s.pos >= r.start && s.pos < r.end);
        if (entry) audience = entry.audience === "developer" ? "developer" : entry.audience === "admin" ? "admin" : "member";
      }
      if (audience === "developer") continue;
      for (const b of banned) {
        if (b.audience === "members" && audience !== "member") continue;
        b.re.lastIndex = 0;
        for (const m of s.text.matchAll(b.re)) hits.push({ file, line: s.line, word: m[0].toLowerCase(), say: b.say });
      }
    }
  }
  return hits;
}

function group<T>(items: T[], key: (t: T) => string): Map<string, T[]> {
  const out = new Map<string, T[]>();
  for (const it of items) {
    const k = key(it);
    if (!out.has(k)) out.set(k, []);
    out.get(k)!.push(it);
  }
  return out;
}

/** Problems between hits and a counted allowlist: new offenders and stale entries. */
export function allowlistProblems(
  hits: Array<{ file: string; key: string; line: number }>,
  allow: Array<{ file: string; key: string; count: number; reason: string }>,
): string[] {
  const problems: string[] = [];
  const groups = group(hits, (h) => `${h.file}\u0000${h.key}`);
  const allowed = new Map(allow.map((a) => [`${a.file}\u0000${a.key}`, a]));
  for (const a of allow) if (!a.reason.trim()) problems.push(`${a.file} "${a.key}": allowlist entry has no reason`);
  for (const [k, hs] of groups) {
    const a = allowed.get(k);
    if (!a) {
      for (const h of hs) problems.push(`${h.file}:${h.line} — "${h.key}"`);
    } else if (hs.length > a.count) {
      problems.push(`${hs[0]!.file} "${hs[0]!.key}": ${hs.length} hits, allowlist says ${a.count}`);
    } else if (hs.length < a.count) {
      problems.push(`${hs[0]!.file} "${hs[0]!.key}": stale allowlist entry (${hs.length} hits, count ${a.count})`);
    }
  }
  for (const [k, a] of allowed) if (!groups.has(k)) problems.push(`${a.file} "${a.key}": stale allowlist entry (no hits)`);
  return problems;
}

// ---------------------------------------------------------------------------
// The real tree, read once.

function readTree(): Map<string, string> {
  const files = new Map<string, string>();
  for (const full of walkSourceFiles(SRC_DIR)) {
    files.set(path.relative(SRC_DIR, full).split(path.sep).join("/"), readFileSync(full, "utf8"));
  }
  return files;
}

const FIXTURE_NAV = `
import { AdminDiagnosticsView } from "../admin/AdminDiagnosticsView";
import { AdminKnowledgeGraphView } from "../admin/AdminKnowledgeGraphView";
import { MeConnectorsView } from "../me/MeConnectorsView";
import { AdminConnectorCredentialsView } from "../admin/AdminConnectorCredentialsView";
import { MeProfileView } from "../me/MeProfileView";
const C = (c) => c;
export const SETTINGS = [
  { slug: "diagnostics", title: "Tools and capabilities", audience: "developer", Component: C(AdminDiagnosticsView) },
  { slug: "knowledge-graph", title: "FalkorDB", audience: "admin", Component: C(AdminKnowledgeGraphView) },
  { slug: "connections", title: "Connected services", audience: "everyone", scope: { mine: C(MeConnectorsView), household: C(AdminConnectorCredentialsView) } },
  { slug: "profile", title: "Profile", audience: "everyone", Component: C(MeProfileView) },
];
export const NOTE_COPY = "FalkorDB";
`;

describe("visibleStrings collector", () => {
  const f = (src: string, file = "features/x/A.tsx") => visibleStrings(file, src).map((s) => `${s.kind}:${s.text}`);

  it("collects JSX text", () => {
    expect(f("export const A = () => <p>Ollama is down</p>;")).toEqual(["jsx-text:Ollama is down"]);
  });
  it("collects visible attribute strings", () => {
    expect(
      f(
        `export const A = () => (<X title="Scope" aria-label="Scope list" placeholder="Pick one" label="Name" description="Who" helperText="Help" message="Nope" ariaLabel={\`Scope \${n}\`} />);`,
      ).map((s) => s.split(":")[1]),
    ).toEqual(["Scope", "Scope list", "Pick one", "Name", "Who", "Help", "Nope", "Scope …"]);
  });
  it("collects brace children, toast and notify calls, and the props of kit components", () => {
    const src = `
      export const A = () => (<div>{"Entity list"}{\`Plain template\`}{ok ? "Yes entity" : "No"}<ErrorState message="Entity gone" /></div>);
      function go() { toast("Saved entity"); toast.success("Done entity"); notifyDone("Key entity"); }
      const actions = [{ label: "Entity actions" }];`;
    expect(f(src)).toEqual(
      expect.arrayContaining([
        "jsx-expr:Entity list",
        "jsx-expr:Plain template",
        "jsx-expr:Yes entity",
        "jsx-attr:Entity gone",
        "call-arg:Saved entity",
        "call-arg:Done entity",
        "call-arg:Key entity",
        "prop:Entity actions",
      ]),
    );
  });
  it("collects the string values of objects exported from copy/*.ts", () => {
    expect(f(`export const x = { a: "Entity one", b: ["Entity two"] }; const hidden = { c: "Entity three" };`, "copy/x.ts")).toEqual([
      "copy-const:Entity one",
      "copy-const:Entity two",
    ]);
  });
  it("collects *_COPY style constants (copy-const)", () => {
    expect(
      f(
        'export const GENERIC_COPY = "Entity copy"; const A_MESSAGE = `Entity message`; export const TEMPORARY_LEAVE_CONFIRM = "Entity confirm"; const kind = "entity kind";',
        "features/x/e.ts",
      ),
    ).toEqual(["copy-const:Entity copy", "copy-const:Entity message", "copy-const:Entity confirm"]);
  });
  it("collects strings returned from mapper functions (mapper-return)", () => {
    const src = `
      export function humaniseThing(s: number) { if (s === 1) return "Entity one"; return \`Entity \${s}\`; }
      export const formatSaveMessage = (s: number) => (s ? "Entity arrow" : "Entity two");
      function other() { return "entity ignored"; }`;
    expect(f(src, "features/x/m.ts")).toEqual([
      "mapper-return:Entity one",
      "mapper-return:Entity …",
      "mapper-return:Entity arrow",
      "mapper-return:Entity two",
    ]);
  });
  it("skips imports, types, property names, comparisons, class names, data and test attributes, keys, urls and comments", () => {
    const src = `
      import { Scope } from "entity-lib";
      export { x } from "entity-other";
      type Scope = "entity" | "mine";
      interface P { kind: "entity" }
      // Ollama comment
      /* Ollama block */
      const entity = { Ollama: 1 };
      export const A = ({ s }: { s: "entity" }) => (
        <div className="entity" data-kind="entity" data-testid="entity" key="entity" id="entity" href="https://ollama.com" role="entity">
          {s === "entity" ? 1 : 2}
          {s !== "ollama" && null}
          <X queryKey={["entity"]} to="/entities" />
        </div>
      );
      switch (a) { case "entity": break; }`;
    expect(f(src)).toEqual([]);
  });
  it("reports 1-based line numbers", () => {
    const hits = visibleStrings("features/x/A.tsx", "export const A = () => (\n  <div>\n    <p>Entity</p>\n  </div>\n);");
    expect(hits.map((h) => h.line)).toEqual([3]);
  });
});

describe("audience of files", () => {
  const known = new Set([
    "features/admin/AdminDiagnosticsView.tsx",
    "features/admin/AdminKnowledgeGraphView.tsx",
    "features/me/MeConnectorsView.tsx",
    "features/admin/AdminConnectorCredentialsView.tsx",
    "features/me/MeProfileView.tsx",
  ]);

  it("maps developer and admin views from the nav entries through their imports", () => {
    const r = settingsAudienceFiles(FIXTURE_NAV, known);
    expect(r.developer).toEqual(["features/admin/AdminDiagnosticsView.tsx"]);
    expect(r.admin).toEqual([
      "features/admin/AdminConnectorCredentialsView.tsx",
      "features/admin/AdminKnowledgeGraphView.tsx",
    ]);
    expect(r.member).toEqual(["features/me/MeConnectorsView.tsx", "features/me/MeProfileView.tsx"]);
    expect(settingsAudienceFiles(FIXTURE_NAV).developer).toEqual(["features/admin/AdminDiagnosticsView.tsx"]);
  });

  it("on the real nav, returns exactly the developer and admin views", () => {
    const tree = readTree();
    const r = settingsAudienceFiles(tree.get(NAV_FILE)!, new Set(tree.keys()));
    expect(r.developer).toEqual([
      "features/admin/AdminDiagnosticsView.tsx",
      "features/admin/AdminFeatureFlagsView.tsx",
      "features/admin/AdminSafetyPlaygroundView.tsx",
      "features/me/MeToolsCapabilitiesView.tsx",
    ]);
    // AdminIntegrityView is a section of Health (admin) since LUM-1061: admin by import, not a seed.
    expect(r.admin).toEqual([
      "features/admin/AdminAppsView.tsx",
      "features/admin/AdminAuditView.tsx",
      "features/admin/AdminConnectorCredentialsView.tsx",
      "features/admin/AdminConnectorPermissionsView.tsx",
      "features/admin/AdminFamilyFolderView.tsx",
      "features/admin/AdminHouseView.tsx",
      "features/admin/AdminKnowledgeGraphView.tsx",
      "features/admin/AdminMcpTokensView.tsx",
      "features/admin/AdminOnlineActivityView.tsx",
      "features/admin/AdminPrivacyModeView.tsx",
      "features/admin/AdminSearchSettingsView.tsx",
      "features/admin/AdminSecureAddressView.tsx",
      "features/admin/AdminSharedItemsView.tsx",
      "features/admin/AdminStopPhrasesView.tsx",
      "features/admin/AdminSystemMailView.tsx",
      "features/admin/AdminSystemStatusView.tsx",
      "features/admin/AdminTextCleanerView.tsx",
      "features/admin/AdminUsersView.tsx",
      "features/admin/AdminWebSearchView.tsx",
      "features/admin/AnswerRatingsCard.tsx",
    ]);
  });

  it("on the real tree the Data check section is admin (it sits inside Health)", () => {
    const tree = readTree();
    expect(fileAudiences(tree, tree.get(NAV_FILE)!).get("features/admin/AdminIntegrityView.tsx")).toBe("admin");
  });

  it("a helper takes its audience from who imports it", () => {
    const view = (name: string, imports: string[]) => `${imports.map((i) => `import "${i}";`).join("\n")}\nexport const ${name} = 1;`;
    const nav = FIXTURE_NAV;
    const base = new Map<string, string>([
      [NAV_FILE, nav],
      ["features/admin/AdminDiagnosticsView.tsx", view("D", ["./devHelper"])],
      ["features/admin/AdminKnowledgeGraphView.tsx", view("K", ["./adminHelper", "./sharedHelper", "./chainA", "./cycleA"])],
      ["features/admin/AdminConnectorCredentialsView.tsx", view("H", ["./adminHelper", "./chainA", "./cycleB"])],
      ["features/me/MeConnectorsView.tsx", view("M", ["../admin/sharedHelper"])],
      ["features/me/MeProfileView.tsx", view("P", [])],
      ["features/admin/devHelper.ts", view("a", [])],
      ["features/admin/adminHelper.ts", view("b", [])],
      ["features/admin/sharedHelper.ts", view("c", [])],
      ["features/admin/chainA.ts", view("d", ["./chainB"])],
      ["features/admin/chainB.ts", view("e", [])],
      ["features/admin/cycleA.ts", view("f", ["./cycleB"])],
      ["features/admin/cycleB.ts", view("g", ["./cycleA"])],
      ["features/lonely.ts", view("h", [])],
    ]);
    // shared helper imported by a member view too
    const aud = fileAudiences(base, nav);
    expect(aud.get("features/admin/devHelper.ts")).toBe("developer");
    expect(aud.get("features/admin/adminHelper.ts")).toBe("admin");
    expect(aud.get("features/admin/sharedHelper.ts")).toBe("member");
    expect(aud.get("features/admin/chainA.ts")).toBe("admin");
    expect(aud.get("features/admin/chainB.ts")).toBe("admin");
    expect(aud.get("features/admin/cycleA.ts")).toBe("admin");
    expect(aud.get("features/admin/cycleB.ts")).toBe("admin");
    expect(aud.get("features/lonely.ts")).toBe("member");
  });

  it("on the real tree the knowledge-graph helpers are admin and the privacy words are member", () => {
    const tree = readTree();
    const aud = fileAudiences(tree, tree.get(NAV_FILE)!);
    expect(aud.get("features/admin/knowledgeGraphCopy.ts")).toBe("admin");
    expect(aud.get("components/GraphOfferLine.tsx")).toBe("admin");
    expect(aud.get("features/admin/privacyWords.ts")).toBe("member");
  });

  it("relativeImports resolves @/ and relative paths", () => {
    expect(relativeImports("features/x/A.tsx", `import a from "@/copy/help"; import b from "../y/B"; import "react";`)).toEqual([
      "copy/help.ts",
      "features/y/B.tsx",
    ]);
  });
});

describe("vocabulary rule", () => {
  const audiences = (m: Record<string, Audience>) => new Map(Object.entries(m));
  const run = (files: Record<string, string>, aud: Record<string, Audience> = {}) =>
    vocabularyHits(new Map(Object.entries(files)), "", audiences(aud)).map((h) => `${h.file}:${h.line} — "${h.word}" (say "${h.say}")`);

  it("fails on a planted offender with a message that says what to write", () => {
    expect(run({ "features/x/A.tsx": "export const A = () => <p>Ollama</p>;" })).toEqual([
      'features/x/A.tsx:1 — "ollama" (say "local AI")',
    ]);
  });
  it("a members-only word passes in an admin file and fails in a member file", () => {
    const files = { "features/x/A.tsx": "export const A = () => <p>FalkorDB</p>;" };
    expect(run(files, { "features/x/A.tsx": "admin" })).toEqual([]);
    expect(run(files, { "features/x/A.tsx": "member" })).toHaveLength(1);
  });
  it("developer files and api files are exempt", () => {
    const files = { "features/x/A.tsx": "export const A = () => <p>Ollama</p>;", "api/y.ts": 'export const a = { label: "Ollama" };' };
    expect(run(files, { "features/x/A.tsx": "developer" })).toEqual([]);
  });
  it("judges settingsNav.ts per entry", () => {
    const hits = vocabularyHits(new Map([[NAV_FILE, FIXTURE_NAV]]), FIXTURE_NAV, audiences({ [NAV_FILE]: "member" }));
    // "Tools and capabilities" (developer entry) and "FalkorDB" (admin entry) pass;
    // the stray paragraph outside the entries is judged as member-visible.
    expect(hits.map((h) => `${h.word}`)).toEqual(["falkordb"]);
    expect(hits[0]!.line).toBeGreaterThan(10);
  });
  it("matches the lower-case and sentence-case forms, but not 'core features'", () => {
    const text = (t: string) => ({ "features/x/A.tsx": `export const A = () => <p>${t}</p>;` });
    expect(run(text("the ollama box"))).toHaveLength(1);
    expect(run(text("some core features"))).toEqual([]);
    expect(run(text("Core is down"))).toHaveLength(1);
    expect(run(text("Open the LLM list"))).toHaveLength(1);
  });
});

describe("allowlist hygiene", () => {
  const hit = (file: string, key: string, line = 1) => ({ file, key, line });
  it("fails a hit that is not allowlisted", () => {
    expect(allowlistProblems([hit("a.tsx", "ollama", 3)], [])).toEqual(['a.tsx:3 — "ollama"']);
  });
  it("fails when a group is larger than the count, and when it is smaller", () => {
    const entry = { file: "a.tsx", key: "ollama", count: 2, reason: "r" };
    expect(allowlistProblems([hit("a.tsx", "ollama"), hit("a.tsx", "ollama"), hit("a.tsx", "ollama")], [entry])).toHaveLength(1);
    expect(allowlistProblems([hit("a.tsx", "ollama")], [entry])[0]).toContain("stale");
    expect(allowlistProblems([hit("a.tsx", "ollama"), hit("a.tsx", "ollama")], [entry])).toEqual([]);
  });
  it("fails a stale entry with no hits and an entry with no reason", () => {
    expect(allowlistProblems([], [{ file: "a.tsx", key: "x", count: 1, reason: "r" }])[0]).toContain("stale");
    expect(allowlistProblems([hit("a.tsx", "x")], [{ file: "a.tsx", key: "x", count: 1, reason: " " }])[0]).toContain("no reason");
  });
});

describe("the repo's own copy", () => {
  const tree = readTree();
  const nav = tree.get(NAV_FILE)!;
  const audiences = fileAudiences(tree, nav);

  it("uses the glossary's names (every hit is allowlisted with a reason)", () => {
    const hits = vocabularyHits(tree, nav, audiences).map((h) => ({ file: h.file, key: h.word, line: h.line }));
    const allow = VOCABULARY_ALLOWLIST.map((a) => ({ file: a.file, key: a.word.toLowerCase(), count: a.count, reason: a.reason }));
    expect(allowlistProblems(hits, allow)).toEqual([]);
  });
});

describe("raw error ratchet", () => {
  const reads = (src: string, file = "features/x/A.tsx") => rawErrorReads(file, src).map((r) => r.expr);

  it("flags .detail / .message of a caught error and of *.error", () => {
    expect(reads("const a = e.detail; const b = err.message; const c = q.error.detail; const d = list.error?.message;")).toEqual([
      "e.detail",
      "err.message",
      "q.error.detail",
      "list.error.message",
    ]);
  });
  it("allows reads that only compare, parse, test or log", () => {
    const src = `
      if (e.detail === "busy") {}  if (err.detail != "x") {}
      JSON.parse(e.detail);  e.detail.includes("AUTH");  e.detail.startsWith("a");  e.message.endsWith("b");
      e.detail.match(/x/);  e.detail.length;  /x/.test(e.detail);  typeof e.detail;
      console.error(e.message);  describeError(e.detail);  humaniseThing(e.detail);  formatSaveMessage(e.detail);
      outboxErrorToMessage(e.message);  messageForThing(e.detail);  integrityErrorText(e.detail);
      const el = <div data-detail={e.detail} />;`;
    expect(reads(src)).toEqual([]);
  });
  it("fails on setErr(e instanceof ApiError ? e.detail : 'x')", () => {
    expect(reads(`setErr(e instanceof ApiError ? e.detail : "x");`)).toEqual(["e.detail"]);
  });
  it("ignores api/** and copy/errors.ts", () => {
    expect(reads("const a = e.detail;", "api/x.ts")).toEqual([]);
    expect(reads("const a = e.detail;", "copy/errors.ts")).toEqual([]);
  });
  it("counts identical reads per (file, expr)", () => {
    const src = "a(e.detail); b(e.detail); c(e.detail);";
    const hits = rawErrorReads("features/x/A.tsx", src).map((r) => ({ file: r.file, key: r.expr, line: r.line }));
    expect(allowlistProblems(hits, [{ file: "features/x/A.tsx", key: "e.detail", count: 2, reason: "r" }])).toHaveLength(1);
  });

  it("the repo renders no raw server text (reads are allowlisted with a reason)", () => {
    const hits: Array<{ file: string; key: string; line: number }> = [];
    for (const [file, src] of readTree()) for (const r of rawErrorReads(file, src)) hits.push({ file, key: r.expr, line: r.line });
    const allow = RAW_ERROR_ALLOWLIST.map((a) => ({ file: a.file, key: a.expr, count: a.count, reason: a.reason }));
    expect(allowlistProblems(hits, allow)).toEqual([]);
  });
});

describe("toast ratchet", () => {
  it("detects a sonner toast import, and nothing else", () => {
    expect(toastImports("features/x/A.tsx", 'import { toast } from "sonner";')).toBe(true);
    expect(toastImports("features/x/A.tsx", 'import { Toaster } from "sonner";')).toBe(false);
    expect(toastImports("features/x/A.tsx", 'import { toast } from "./toast";')).toBe(false);
  });
  it("only the feedback module (and the toaster host) imports toast", () => {
    const offenders = [...readTree()]
      .filter(([file, src]) => toastImports(file, src) && !TOAST_IMPORTERS.has(file) && !TOAST_ALLOWLIST.includes(file))
      .map(([file]) => file);
    expect(offenders).toEqual([]);
  });
  it("the allowlist has no stale entries (remove a file once it uses copy/feedback)", () => {
    const tree = readTree();
    expect(TOAST_ALLOWLIST.filter((f) => !toastImports(f, tree.get(f) ?? ""))).toEqual([]);
  });
});

describe("trustServerMessage", () => {
  it("appears only in the formatter, the two shared-items views and un-sharing a chat", () => {
    const users = [...readTree()]
      .filter(([, src]) => /trustServerMessage/.test(stripComments(src)))
      .map(([file]) => file)
      .sort();
    expect(users).toEqual([...TRUST_FILES].sort());
  });
});
