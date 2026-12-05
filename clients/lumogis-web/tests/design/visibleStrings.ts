// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1016 — a pure collector over the TypeScript AST (no type checker), used by
// `vocabulary.test.ts`. Not a test file. It answers three questions about a source
// file: which strings can a person read (`visibleStrings`), where does the code
// render raw server text (`rawErrorReads`), and who sees each file (the audience
// walk). It collects from a short whitelist of contexts, so identifiers, types,
// comparisons, class names, test ids, keys, URLs and comments never appear.

import path from "node:path";

import ts from "typescript";

export type VisibleKind =
  | "jsx-text"
  | "jsx-attr"
  | "jsx-expr"
  | "call-arg"
  | "prop"
  | "copy-const"
  | "mapper-return";

export interface VisibleString {
  file: string;
  line: number;
  /** Offset in the source, for per-entry audience judging (settingsNav.ts). */
  pos: number;
  text: string;
  kind: VisibleKind;
}

export interface RawErrorRead {
  file: string;
  line: number;
  expr: string;
}

const VISIBLE_ATTRS = new Set([
  "title",
  "aria-label",
  "ariaLabel",
  "placeholder",
  "label",
  "description",
  "helperText",
  "message",
  "alt",
  "retryLabel",
  "hint",
  "caption",
  "tooltip",
  "subtitle",
  "heading",
  "emptyLabel",
]);
const VISIBLE_PROPS = new Set([
  "label",
  "title",
  "description",
  "message",
  "helperText",
  "placeholder",
  "ariaLabel",
  "hint",
  "heading",
  "subtitle",
  "emptyText",
  "retryLabel",
]);
const CALL_RE = /^(toast(\.\w+)?|notify(Done|Saved|Removed))$/;
const COPY_CONST_RE = /(COPY|_MESSAGE|_TEXT|_CONFIRM|_LABEL)$/;
const MAPPER_RE = /^(humanise\w*|format\w*Message|describe\w*|\w*Message|\w*ErrorText|messageFor\w*|\w*Copy)$/;
const COPY_EXEMPT = new Set(["copy/glossary.ts"]);

function parse(file: string, source: string): ts.SourceFile {
  const kind = file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  return ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, kind);
}

function lineOf(sf: ts.SourceFile, pos: number): number {
  return sf.getLineAndCharacterOfPosition(pos).line + 1;
}

function readable(text: string): boolean {
  const t = text.trim();
  if (!t || !/[A-Za-z]/.test(t)) return false;
  if (t.startsWith("/") || t.startsWith("http")) return false;
  return true;
}

/** String literals reachable from an expression without calling anything or comparing. */
function stringsIn(expr: ts.Node | undefined, sf: ts.SourceFile): Array<{ pos: number; text: string }> {
  if (!expr) return [];
  if (ts.isStringLiteral(expr) || ts.isNoSubstitutionTemplateLiteral(expr)) {
    return [{ pos: expr.getStart(sf), text: expr.text }];
  }
  if (ts.isTemplateExpression(expr)) {
    const parts = [expr.head.text, ...expr.templateSpans.map((s) => s.literal.text)];
    return [{ pos: expr.getStart(sf), text: parts.join("…") }];
  }
  if (ts.isParenthesizedExpression(expr) || ts.isAsExpression(expr) || ts.isNonNullExpression(expr)) {
    return stringsIn(expr.expression, sf);
  }
  if (ts.isConditionalExpression(expr)) {
    return [...stringsIn(expr.whenTrue, sf), ...stringsIn(expr.whenFalse, sf)];
  }
  if (ts.isBinaryExpression(expr)) {
    const k = expr.operatorToken.kind;
    if (
      k === ts.SyntaxKind.AmpersandAmpersandToken ||
      k === ts.SyntaxKind.BarBarToken ||
      k === ts.SyntaxKind.QuestionQuestionToken
    ) {
      return stringsIn(expr.right, sf);
    }
    if (k === ts.SyntaxKind.PlusToken) return [...stringsIn(expr.left, sf), ...stringsIn(expr.right, sf)];
  }
  return [];
}

function calleeName(call: ts.CallExpression): string {
  const e = call.expression;
  if (ts.isIdentifier(e)) return e.text;
  if (ts.isPropertyAccessExpression(e)) {
    const left = e.expression;
    return ts.isIdentifier(left) ? `${left.text}.${e.name.text}` : e.name.text;
  }
  return "";
}

function enclosingFunctionName(node: ts.Node): string | null {
  for (let n: ts.Node | undefined = node.parent; n; n = n.parent) {
    if (ts.isFunctionDeclaration(n) && n.name) return n.name.text;
    if (ts.isFunctionExpression(n) || ts.isArrowFunction(n)) {
      const p = n.parent;
      if (p && ts.isVariableDeclaration(p) && ts.isIdentifier(p.name)) return p.name.text;
      if (ts.isFunctionExpression(n) && n.name) return n.name.text;
      return null;
    }
    if (ts.isMethodDeclaration(n) && ts.isIdentifier(n.name)) return n.name.text;
  }
  return null;
}

export function visibleStrings(file: string, source: string): VisibleString[] {
  const sf = parse(file, source);
  const found = new Map<number, VisibleString>();
  const add = (kind: VisibleKind, items: Array<{ pos: number; text: string }>) => {
    for (const it of items) {
      if (!readable(it.text) || found.has(it.pos)) continue;
      found.set(it.pos, { file, line: lineOf(sf, it.pos), pos: it.pos, text: it.text, kind });
    }
  };
  const copyFile = /^copy\/[^/]+\.ts$/.test(file) && !COPY_EXEMPT.has(file);

  const visit = (node: ts.Node): void => {
    if (
      ts.isImportDeclaration(node) ||
      ts.isExportDeclaration(node) ||
      ts.isTypeAliasDeclaration(node) ||
      ts.isInterfaceDeclaration(node) ||
      ts.isTypeNode(node)
    ) {
      return;
    }
    if (ts.isJsxText(node)) {
      const text = node.getText(sf).replace(/\s+/g, " ").trim();
      if (text) {
        const lead = node.getText(sf).search(/\S/);
        add("jsx-text", [{ pos: node.getStart(sf) + Math.max(0, lead), text }]);
      }
    } else if (ts.isJsxAttribute(node)) {
      const name = ts.isIdentifier(node.name) ? node.name.text : "";
      if (VISIBLE_ATTRS.has(name) && node.initializer) {
        const init = node.initializer;
        if (ts.isStringLiteral(init)) add("jsx-attr", [{ pos: init.getStart(sf), text: init.text }]);
        else if (ts.isJsxExpression(init)) add("jsx-attr", stringsIn(init.expression, sf));
      }
    } else if (ts.isJsxExpression(node) && (ts.isJsxElement(node.parent) || ts.isJsxFragment(node.parent))) {
      add("jsx-expr", stringsIn(node.expression, sf));
    } else if (ts.isCallExpression(node) && CALL_RE.test(calleeName(node))) {
      for (const a of node.arguments) add("call-arg", stringsIn(a, sf));
    } else if (ts.isPropertyAssignment(node)) {
      const key = ts.isIdentifier(node.name) || ts.isStringLiteral(node.name) ? node.name.text : "";
      if (VISIBLE_PROPS.has(key)) add("prop", stringsIn(node.initializer, sf));
    } else if (ts.isVariableStatement(node) && node.parent === sf) {
      for (const d of node.declarationList.declarations) {
        if (!d.initializer || !ts.isIdentifier(d.name)) continue;
        if (COPY_CONST_RE.test(d.name.text)) add("copy-const", stringsIn(d.initializer, sf));
        if (copyFile && node.modifiers?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword)) {
          const walkLiterals = (n: ts.Node): void => {
            if (ts.isTypeNode(n)) return;
            if (ts.isPropertyAssignment(n)) add("copy-const", stringsIn(n.initializer, sf));
            if (ts.isArrayLiteralExpression(n)) {
              for (const el of n.elements) add("copy-const", stringsIn(el, sf));
            }
            ts.forEachChild(n, walkLiterals);
          };
          walkLiterals(d.initializer);
        }
      }
    } else if (ts.isReturnStatement(node)) {
      const fn = enclosingFunctionName(node);
      if (fn && MAPPER_RE.test(fn)) add("mapper-return", stringsIn(node.expression, sf));
    } else if (ts.isArrowFunction(node) && !ts.isBlock(node.body)) {
      const p = node.parent;
      if (p && ts.isVariableDeclaration(p) && ts.isIdentifier(p.name) && MAPPER_RE.test(p.name.text)) {
        add("mapper-return", stringsIn(node.body, sf));
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return [...found.values()].sort((a, b) => a.pos - b.pos);
}

// ---------------------------------------------------------------------------
// Raw server text rendered from a caught error.

const ERROR_IDENTS = new Set(["e", "err", "error", "ex", "exc", "caught"]);
const SAFE_CALL_RE =
  /^(describeError|humanise\w*|format\w*Message|describe\w*Failure|\w*ErrorText|\w*ErrorCode|messageFor\w*|attachmentSendError|dictationErrorMessage|outboxErrorToMessage)$/;
const SAFE_RECEIVER_METHODS = new Set(["includes", "startsWith", "endsWith", "match", "test", "length"]);
const RAW_EXEMPT = (file: string): boolean => file.startsWith("api/") || file === "copy/errors.ts";

function isErrorRead(n: ts.PropertyAccessExpression): boolean {
  const prop = n.name.text;
  if (prop !== "detail" && prop !== "message") return false;
  const base = n.expression;
  if (ts.isIdentifier(base)) return ERROR_IDENTS.has(base.text);
  if (ts.isPropertyAccessExpression(base)) return base.name.text === "error";
  return false;
}

function allowedRawRead(n: ts.PropertyAccessExpression): boolean {
  let child: ts.Node = n;
  let p: ts.Node = n.parent;
  while (ts.isParenthesizedExpression(p) || ts.isNonNullExpression(p) || ts.isAsExpression(p)) {
    child = p;
    p = p.parent;
  }
  if (ts.isBinaryExpression(p)) {
    const k = p.operatorToken.kind;
    return (
      k === ts.SyntaxKind.EqualsEqualsEqualsToken ||
      k === ts.SyntaxKind.ExclamationEqualsEqualsToken ||
      k === ts.SyntaxKind.EqualsEqualsToken ||
      k === ts.SyntaxKind.ExclamationEqualsToken
    );
  }
  if (ts.isTypeOfExpression(p)) return true;
  if (ts.isPropertyAccessExpression(p) && p.expression === child) return SAFE_RECEIVER_METHODS.has(p.name.text);
  if (ts.isCallExpression(p) && p.arguments.includes(child as ts.Expression)) {
    const callee = p.expression;
    const text = ts.isIdentifier(callee)
      ? callee.text
      : ts.isPropertyAccessExpression(callee)
        ? callee.name.text
        : "";
    if (SAFE_CALL_RE.test(text)) return true;
    if (ts.isPropertyAccessExpression(callee)) {
      const left = callee.expression;
      if (ts.isIdentifier(left) && left.text === "JSON" && callee.name.text === "parse") return true;
      if (ts.isIdentifier(left) && left.text === "console") return true;
      if (callee.name.text === "test") return true;
    }
    return false;
  }
  if (ts.isJsxExpression(p) && ts.isJsxAttribute(p.parent)) {
    const name = p.parent.name;
    return ts.isIdentifier(name) && name.text.startsWith("data-");
  }
  return false;
}

export function rawErrorReads(file: string, source: string): RawErrorRead[] {
  if (RAW_EXEMPT(file)) return [];
  const sf = parse(file, source);
  const out: RawErrorRead[] = [];
  const visit = (node: ts.Node): void => {
    if (ts.isImportDeclaration(node) || ts.isTypeNode(node)) return;
    if (ts.isPropertyAccessExpression(node) && isErrorRead(node) && !allowedRawRead(node)) {
      out.push({ file, line: lineOf(sf, node.getStart(sf)), expr: node.getText(sf).replace(/\?\./g, ".") });
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return out;
}

/** True when the source imports `toast` from "sonner". */
export function toastImports(file: string, source: string): boolean {
  const sf = parse(file, source);
  for (const st of sf.statements) {
    if (!ts.isImportDeclaration(st) || !ts.isStringLiteral(st.moduleSpecifier)) continue;
    if (st.moduleSpecifier.text !== "sonner") continue;
    const nb = st.importClause?.namedBindings;
    if (nb && ts.isNamedImports(nb) && nb.elements.some((el) => (el.propertyName ?? el.name).text === "toast")) {
      return true;
    }
  }
  return false;
}

// ---------------------------------------------------------------------------
// Who sees a file.

export type Audience = "developer" | "admin" | "member";
const NAV_FILE = "features/settings/settingsNav.ts";

function resolveSpec(fromFile: string, spec: string, known?: ReadonlySet<string>): string | null {
  let base: string;
  if (spec.startsWith("@/")) base = spec.slice(2);
  else if (spec.startsWith(".")) base = path.posix.normalize(path.posix.join(path.posix.dirname(fromFile), spec));
  else return null;
  if (known) {
    for (const c of [`${base}.ts`, `${base}.tsx`, base, `${base}/index.ts`, `${base}/index.tsx`]) {
      if (known.has(c)) return c;
    }
    return null;
  }
  if (/\.(ts|tsx)$/.test(base)) return base;
  return /^[A-Z]/.test(path.posix.basename(base)) ? `${base}.tsx` : `${base}.ts`;
}

/** Relative (and `@/`) imports of one file, resolved to src-relative paths. */
export function relativeImports(file: string, source: string, known?: ReadonlySet<string>): string[] {
  const sf = parse(file, source);
  const out = new Set<string>();
  for (const st of sf.statements) {
    if (ts.isImportDeclaration(st) && ts.isStringLiteral(st.moduleSpecifier)) {
      const r = resolveSpec(file, st.moduleSpecifier.text, known);
      if (r) out.add(r);
    } else if (ts.isExportDeclaration(st) && st.moduleSpecifier && ts.isStringLiteral(st.moduleSpecifier)) {
      const r = resolveSpec(file, st.moduleSpecifier.text, known);
      if (r) out.add(r);
    }
  }
  return [...out];
}

interface NavEntry {
  audience: string;
  start: number;
  end: number;
  components: Array<{ name: string; role: "component" | "mine" | "household" }>;
}

function navEntries(navSource: string): NavEntry[] {
  const sf = parse(NAV_FILE, navSource);
  const entries: NavEntry[] = [];
  const visit = (node: ts.Node): void => {
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.name.text === "SETTINGS") {
      let init = node.initializer;
      while (init && (ts.isAsExpression(init) || ts.isParenthesizedExpression(init))) init = init.expression;
      if (init && ts.isArrayLiteralExpression(init)) {
        for (const el of init.elements) {
          if (!ts.isObjectLiteralExpression(el)) continue;
          const entry: NavEntry = { audience: "everyone", start: el.getStart(sf), end: el.getEnd(), components: [] };
          const compName = (e: ts.Expression): string | null => {
            if (ts.isCallExpression(e) && e.arguments[0] && ts.isIdentifier(e.arguments[0])) return e.arguments[0].text;
            return ts.isIdentifier(e) ? e.text : null;
          };
          for (const prop of el.properties) {
            if (!ts.isPropertyAssignment(prop) || !ts.isIdentifier(prop.name)) continue;
            const key = prop.name.text;
            if (key === "audience" && ts.isStringLiteral(prop.initializer)) entry.audience = prop.initializer.text;
            if (key === "Component") {
              const n = compName(prop.initializer);
              if (n) entry.components.push({ name: n, role: "component" });
            }
            if (key === "scope" && ts.isObjectLiteralExpression(prop.initializer)) {
              for (const sp of prop.initializer.properties) {
                if (!ts.isPropertyAssignment(sp) || !ts.isIdentifier(sp.name)) continue;
                const n = compName(sp.initializer);
                if (n && (sp.name.text === "mine" || sp.name.text === "household")) {
                  entry.components.push({ name: n, role: sp.name.text });
                }
              }
            }
          }
          entries.push(entry);
        }
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return entries;
}

/** Character ranges of each SETTINGS entry with its audience, for per-entry judging. */
export function settingsEntryRanges(navSource: string): Array<{ start: number; end: number; audience: string }> {
  return navEntries(navSource).map((e) => ({ start: e.start, end: e.end, audience: e.audience }));
}

function navImportMap(navSource: string, known?: ReadonlySet<string>): Map<string, string> {
  const sf = parse(NAV_FILE, navSource);
  const map = new Map<string, string>();
  for (const st of sf.statements) {
    if (!ts.isImportDeclaration(st) || !ts.isStringLiteral(st.moduleSpecifier)) continue;
    const nb = st.importClause?.namedBindings;
    if (!nb || !ts.isNamedImports(nb)) continue;
    const r = resolveSpec(NAV_FILE, st.moduleSpecifier.text, known);
    if (!r) continue;
    for (const el of nb.elements) map.set(el.name.text, r);
  }
  return map;
}

/**
 * Admin views that a page for everyone mounts only for admins (LUM-1061: Settings →
 * AI models and Knowledge graph pick their blocks by role). The nav cannot see the
 * role check, so these are seeded as admin here; each one's importer must gate it.
 */
export const ROLE_GATED_ADMIN_VIEWS: readonly string[] = [
  "features/admin/AdminKnowledgeGraphView.tsx",
  "features/admin/AdminPrivacyModeView.tsx",
  "features/admin/AdminSearchSettingsView.tsx",
  "features/admin/AnswerRatingsCard.tsx",
];

export function settingsAudienceFiles(
  navSource: string,
  known?: ReadonlySet<string>,
): { developer: string[]; admin: string[]; member: string[] } {
  const imports = navImportMap(navSource, known);
  const out = { developer: new Set<string>(), admin: new Set<string>(), member: new Set<string>() };
  for (const e of navEntries(navSource)) {
    for (const c of e.components) {
      const file = imports.get(c.name);
      if (!file) continue;
      const bucket =
        e.audience === "developer"
          ? out.developer
          : e.audience === "admin" || c.role === "household"
            ? out.admin
            : out.member;
      bucket.add(file);
    }
  }
  for (const f of ROLE_GATED_ADMIN_VIEWS) if (!known || known.has(f)) out.admin.add(f);
  return {
    developer: [...out.developer].sort(),
    admin: [...out.admin].sort(),
    member: [...out.member].sort(),
  };
}

export function fileAudiences(files: ReadonlyMap<string, string>, navSource: string): Map<string, Audience> {
  const known = new Set(files.keys());
  const seeds = settingsAudienceFiles(navSource, known);
  const seeded = new Map<string, Audience>();
  for (const f of seeds.member) if (!ROLE_GATED_ADMIN_VIEWS.includes(f)) seeded.set(f, "member");
  for (const f of seeds.admin) if (!seeded.has(f)) seeded.set(f, "admin");
  for (const f of seeds.developer) if (!seeded.has(f)) seeded.set(f, "developer");
  const importers = new Map<string, Set<string>>();
  for (const [file, src] of files) {
    if (file === NAV_FILE) continue; // the nav → view edge is not an import for audience purposes
    for (const target of relativeImports(file, src, known)) {
      if (!importers.has(target)) importers.set(target, new Set());
      importers.get(target)!.add(file);
    }
  }
  const result = new Map<string, Audience>();
  for (const f of files.keys()) result.set(f, seeded.get(f) ?? "member");
  // Fixpoint over files that are not seeded: start from member, then demote from the
  // top: a file whose importers are all developer is developer, all admin-or-developer is admin.
  // Start optimistic (developer) for unseeded files that have importers, then raise.
  const free = [...files.keys()].filter((f) => !seeded.has(f) && f !== NAV_FILE && (importers.get(f)?.size ?? 0) > 0);
  for (const f of free) result.set(f, "developer");
  const rank: Record<Audience, number> = { developer: 0, admin: 1, member: 2 };
  let changed = true;
  while (changed) {
    changed = false;
    for (const f of free) {
      let worst: Audience = "developer";
      for (const imp of importers.get(f) ?? []) {
        const a = result.get(imp) ?? "member";
        if (rank[a] > rank[worst]) worst = a;
      }
      if (worst !== result.get(f)) {
        result.set(f, worst);
        changed = true;
      }
    }
  }
  return result;
}
