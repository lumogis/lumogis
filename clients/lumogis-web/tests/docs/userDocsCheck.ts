// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1010 — pure checks that keep the household docs true to Lumogis Web.
// No file access here: tests/docs/userDocs.test.ts reads the files and passes text in.

export type Finding = { file: string; line: number; message: string };

export function formatFindings(findings: Finding[]): string {
  return findings.map((f) => `${f.file}:${f.line} — ${f.message}`).join("\n");
}

const ARROW = String.raw`(?:→|->)`;

/** 1-based line number of a character offset. */
function lineAt(text: string, index: number): number {
  let line = 1;
  for (let i = 0; i < index; i++) if (text.charCodeAt(i) === 10) line++;
  return line;
}

/** Heading text → the anchor GitHub gives it. */
export function githubSlug(headingText: string): string {
  return headingText
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/<[^>]*>/g, "")
    .replace(/[`*]/g, "")
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\p{M}\p{Pc}\- ]/gu, "")
    .replace(/ /g, "-");
}

/** Lines of `markdown` outside fenced code blocks, with their 1-based numbers. */
function proseLines(markdown: string): Array<{ line: number; text: string }> {
  const out: Array<{ line: number; text: string }> = [];
  let fence: string | null = null;
  markdown.split(/\r?\n/).forEach((text, i) => {
    const m = /^\s*(```|~~~)/.exec(text);
    if (m) {
      if (fence === null) fence = m[1];
      else if (fence === m[1]) fence = null;
      return;
    }
    if (fence === null) out.push({ line: i + 1, text });
  });
  return out;
}

/** Every anchor a link into `markdown` may use: heading slugs and `id` / `name` attributes. */
export function anchorsOf(markdown: string): Set<string> {
  const anchors = new Set<string>();
  const seen = new Map<string, number>();
  for (const { text } of proseLines(markdown)) {
    const h = /^#{1,6}\s+(.*?)\s*#*\s*$/.exec(text);
    if (!h) continue;
    const slug = githubSlug(h[1]);
    const n = seen.get(slug) ?? 0;
    seen.set(slug, n + 1);
    anchors.add(n === 0 ? slug : `${slug}-${n}`);
  }
  for (const m of markdown.matchAll(/<[^>]*\b(?:id|name)="([^"]+)"[^>]*>/g)) anchors.add(m[1]);
  return anchors;
}

function levenshtein(a: string, b: string): number {
  const prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    let diag = prev[0];
    prev[0] = i;
    for (let j = 1; j <= b.length; j++) {
      const up = prev[j];
      prev[j] = Math.min(prev[j] + 1, prev[j - 1] + 1, diag + (a[i - 1] === b[j - 1] ? 0 : 1));
      diag = up;
    }
  }
  return prev[b.length];
}

function closest(text: string, titles: string[]): string {
  const t = text.toLowerCase();
  let best = titles[0] ?? "";
  let bestDistance = Infinity;
  for (const title of titles) {
    const d = levenshtein(t, title.toLowerCase());
    if (d < bestDistance) {
      bestDistance = d;
      best = title;
    }
  }
  return best;
}

export interface NavShape {
  titles: string[];
  groups: Array<{ title: string; pages: string[] }>;
}

/** Text after a `Settings →`: whitespace collapsed (a wrapped line is one space), emphasis marks skipped. */
function afterArrow(markdown: string, from: number): string {
  return markdown.slice(from, from + 80).replace(/\s+/g, " ").replace(/^[*_`]+/, "");
}

function startsWithTitle(text: string, candidate: string): boolean {
  if (!text.startsWith(candidate)) return false;
  const next = text.slice(candidate.length, candidate.length + 1);
  return next === "" || !/\p{L}/u.test(next);
}

/** Every `Settings → X` must name a real Settings page (or an allowed outside menu). */
export function menuPathFindings(file: string, markdown: string, nav: NavShape, allow: string[]): Finding[] {
  const findings: Finding[] = [];
  for (const m of markdown.matchAll(new RegExp(String.raw`\bSettings\s*${ARROW}\s*`, "g"))) {
    const text = afterArrow(markdown, m.index + m[0].length).replace(/\s*->\s*/g, " → ");
    // A Docker Desktop menu that is also a Lumogis group title ("Advanced") must not
    // excuse "Settings → Advanced → Nonexistent": only the bare name is the Docker menu.
    const dockerMenu = allow.some(
      (a) =>
        startsWithTitle(text, a) &&
        !(nav.groups.some((g) => g.title === a) && text.slice(a.length).trimStart().startsWith("→")),
    );
    if (dockerMenu || nav.titles.concat(nav.groups.flatMap((g) => g.pages.map((p) => `${g.title} → ${p}`))).some((c) => startsWithTitle(text, c))) continue;
    const read = text.slice(0, 40).split(/[*_`.,;:()]/)[0].trim();
    findings.push({
      file,
      line: lineAt(markdown, m.index),
      message: `"Settings → ${read}" is not a Settings page; closest: "${closest(read, nav.titles)}"`,
    });
  }
  return findings;
}

/** A paragraph that names a developer page must also say how to show it. */
export function developerNoteFindings(file: string, markdown: string, devTitles: string[], devGroupTitle: string): Finding[] {
  const findings: Finding[] = [];
  // A paragraph ends at a blank line, and also before each list item or table row, so a
  // note in one bullet does not excuse a mention in the next.
  const paragraphs = markdown.matchAll(/[^\r\n]+(?:\r?\n(?![ \t]*(?:[-*+]|\d+\.|\|)\s)[^\r\n]+)*/g);
  for (const p of paragraphs) {
    const text = p[0]
      .replace(/[*_`]/g, "")
      .replace(/\s+/g, " ")
      .replace(/\s*->\s*/g, " → ");
    if (text.includes("Show developer tools")) continue;
    for (const title of devTitles) {
      const re = new RegExp(
        String.raw`Settings\s*→\s*(?:${escapeRe(devGroupTitle)}\s*→\s*)?${escapeRe(title)}(?!\p{L})`,
        "u",
      );
      if (re.test(text)) {
        findings.push({
          file,
          line: lineAt(markdown, p.index),
          message: `names the developer page "${title}" without saying to turn on "Show developer tools" in the same paragraph`,
        });
      }
    }
  }
  return findings;
}

function escapeRe(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** One finding per match of each rule. Code fences are not exempt. */
export function bannedFindings(file: string, markdown: string, rules: Array<{ name: string; re: RegExp }>): Finding[] {
  const findings: Finding[] = [];
  for (const rule of rules) {
    const re = new RegExp(rule.re.source, rule.re.flags.includes("g") ? rule.re.flags : `${rule.re.flags}g`);
    for (const m of markdown.matchAll(re)) {
      findings.push({ file, line: lineAt(markdown, m.index), message: `${rule.name}: "${m[0]}"` });
    }
  }
  return findings;
}

/** Old Web addresses (`redirectsFrom`), but not API paths that merely end the same way. */
export function oldAddressRule(redirects: string[]): RegExp {
  const alternatives = [...redirects].sort((a, b) => b.length - a.length).map(escapeRe);
  return new RegExp(String.raw`(?<![\w/.])(?:${alternatives.join("|")})(?![\w/-])`, "g");
}

/** `](target)` links and images outside code fences, without external or autolink targets. */
export function relativeLinks(markdown: string): Array<{ line: number; target: string }> {
  const out: Array<{ line: number; target: string }> = [];
  for (const { line, text } of proseLines(markdown)) {
    for (const m of text.matchAll(/\]\(\s*([^)\s]+)(?:\s+"[^"]*")?\s*\)/g)) {
      const target = m[1];
      if (/^(?:https?:|mailto:|<)/i.test(target)) continue;
      out.push({ line, target });
    }
  }
  return out;
}

/** Files the public export writes from docs/public-export/ — keep in step with scripts/create-upstream-export-tree.sh. */
export const EXPORT_PROVIDED: Record<string, string> = {
  "EVALUATION.md": "docs/public-export/EVALUATION.md",
  "CONTRIBUTING-BEGINNERS.md": "docs/public-export/CONTRIBUTING-BEGINNERS.md",
  "docs/LUMOGIS_AGENT_ORIENTATION.md": "docs/public-export/LUMOGIS_AGENT_ORIENTATION.md",
};

export function resolveRepoPath(repoRelative: string, exists: (p: string) => boolean): string | null {
  if (exists(repoRelative)) return repoRelative;
  return Object.prototype.hasOwnProperty.call(EXPORT_PROVIDED, repoRelative) ? EXPORT_PROVIDED[repoRelative] : null;
}

export interface InAppLink {
  from: string;
  path: string;
  anchor?: string;
}

/**
 * Every link from `src/` into the docs. `srcFiles[].text` has its comments stripped already.
 * Collects the exported constants of docLinks and every docUrl("…", "…") call, and refuses
 * a call with a non-literal argument or a hand-written doc URL outside src/copy/docLinks.ts.
 */
export function inAppLinkFindings(
  srcFiles: Array<{ path: string; text: string }>,
  docLinksExports: Record<string, unknown>,
  base: string,
): { links: InAppLink[]; findings: Finding[] } {
  const links: InAppLink[] = [];
  const findings: Finding[] = [];
  for (const [name, value] of Object.entries(docLinksExports)) {
    if (typeof value !== "string" || !value.startsWith(base) || value.length <= base.length) continue;
    const [p, anchor] = value.slice(base.length).split("#");
    links.push({ from: `docLinks.${name}`, path: p, anchor });
  }
  const literal = /^(["'])([^"']*)\1$/;
  for (const f of srcFiles) {
    for (const m of f.text.matchAll(/(?<!function\s+)\bdocUrl\s*\(([^)]*)\)/g)) {
      const args = m[1].split(",").map((a) => a.trim()).filter((a) => a !== "");
      const parts = args.map((a) => literal.exec(a));
      if (args.length < 1 || args.length > 2 || parts.some((x) => x === null)) {
        findings.push({
          file: f.path,
          line: lineAt(f.text, m.index),
          message: "pass string literals to docUrl() so the docs test can check the link",
        });
        continue;
      }
      links.push({ from: f.path, path: parts[0]![2], anchor: parts[1]?.[2] });
    }
    if (f.path !== "src/copy/docLinks.ts") {
      for (const m of f.text.matchAll(/github\.com\/lumogis\/lumogis\/(?:blob|tree)\//g)) {
        findings.push({
          file: f.path,
          line: lineAt(f.text, m.index),
          message: "build doc links with docUrl() in src/copy/docLinks.ts",
        });
      }
    }
  }
  return { links, findings };
}
