// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Maps `marked` lexer tokens to React elements (LUM-1015). Safety rules, the same
// as AnswerText has always had: answer text is model output, so it only ever
// becomes React text nodes. No `dangerouslySetInnerHTML`, no `marked.parse`;
// `html` tokens show as their raw text; images show as text (no <img>, so no
// tracking-pixel fetch); links open only for http(s) and show their host in
// `title`; headings stay bold paragraphs. An unknown token shows its raw text.
// The one element not built from the answer's own text is an internal router link to an
// entry page (LUM-1037): its target comes from an id Core sent, never from the answer. A link
// to exactly the facts page (LUM-1222) is the one internal address an answer's text may open.

import type { ReactNode } from "react";
import { marked, type Token, type Tokens } from "marked";
import { Link } from "react-router-dom";

import { FACTS_PATH } from "../../copy/facts";
import { CodeBlock } from "./CodeBlock";
import { splitLeafWithLinks, type PlannedLink } from "./entryLinks";

const SAFE_LINK = /^https?:\/\//i;
const ALIGN = { left: "text-left", center: "text-center", right: "text-right" } as const;

type Tk = Token | Tokens.Generic;

/**
 * LUM-1037: the links planned for one block (`planEntryLinks`) and a counter that walks the
 * block's linkable leaves in the same order `entryLinks.linkableText` does. Passed only into
 * the places that link: paragraph text, strong / em / del, list items, quotes, body cells.
 */
export interface LinkCtx {
  planned: PlannedLink[];
  leaf: { n: number };
}

function leafNodes(text: string, links: LinkCtx | undefined, key: string): ReactNode {
  if (!links) return text;
  const n = links.leaf.n++;
  const mine = links.planned.filter((l) => l.leaf === n);
  if (mine.length === 0) return text;
  return splitLeafWithLinks(text, mine).map((part, i) =>
    typeof part === "string" ? (
      part
    ) : (
      <Link
        key={`${key}.l${i}`}
        to={`/entities/${encodeURIComponent(part.entity_id)}`}
        className="text-accent-text underline decoration-dotted underline-offset-2"
        data-testid="answer-entry-link"
      >
        {part.text}
      </Link>
    ),
  );
}

function host(href: string): string | undefined {
  try {
    return new URL(href).host || undefined;
  } catch {
    return undefined;
  }
}

/** Whether a fenced `code` token carries its closing fence (an open one is still streaming). */
export function isClosedFence(raw: string, fenced: boolean): boolean {
  if (!fenced) return true;
  const lines = raw.replace(/\n+$/, "").split("\n");
  const open = /^\s{0,3}(`{3,}|~{3,})/.exec(lines[0] ?? "");
  if (!open || lines.length < 2) return false;
  const marker = open[1]!;
  const last = (lines[lines.length - 1] ?? "").trim();
  return last.length >= marker.length && last === marker[0]!.repeat(last.length);
}

export function renderInline(tokens: Tk[] | undefined, keyPrefix: string, links?: LinkCtx): ReactNode[] {
  return (tokens ?? []).map((t, i) => renderInlineToken(t, `${keyPrefix}.${i}`, links));
}

function renderInlineToken(t: Tk, key: string, links?: LinkCtx): ReactNode {
  const tok = t as Tokens.Generic;
  switch (t.type) {
    case "text":
    case "escape":
      return tok.tokens ? (
        <span key={key}>{renderInline(tok.tokens, key, links)}</span>
      ) : (
        leafNodes(tok.text as string, links, key)
      );
    case "strong":
      return <strong key={key}>{renderInline(tok.tokens, key, links)}</strong>;
    case "em":
      return <em key={key}>{renderInline(tok.tokens, key, links)}</em>;
    case "del":
      return <del key={key}>{renderInline(tok.tokens, key, links)}</del>;
    case "codespan":
      return (
        <code key={key} className="rounded bg-muted px-1 py-0.5 font-mono text-[0.85em]">
          {tok.text as string}
        </code>
      );
    case "br":
      return <br key={key} />;
    case "link": {
      const href = String(tok.href ?? "");
      // LUM-1222: Core's own answers point here. A fixed page of this app, so nothing leaves.
      if (href === FACTS_PATH) {
        return (
          <Link key={key} to={FACTS_PATH} className="text-accent-text underline underline-offset-2">
            {renderInline(tok.tokens, key)}
          </Link>
        );
      }
      return SAFE_LINK.test(href) ? (
        <a
          key={key}
          href={href}
          title={host(href)}
          target="_blank"
          rel="noopener noreferrer"
          className="text-accent-text underline underline-offset-2"
        >
          {renderInline(tok.tokens, key)}
        </a>
      ) : (
        // Not http(s): show the text, drop the target (no javascript: or data: links).
        <span key={key}>{renderInline(tok.tokens, key)}</span>
      );
    }
    case "image":
      // Never an <img>: the alt text and the address, as text.
      return <span key={key}>{`${String(tok.text ?? "")} (${String(tok.href ?? "")})`}</span>;
    case "checkbox":
      return <span key={key}>{tok.checked ? "☑ " : "☐ "}</span>;
    default:
      return <span key={key}>{String(tok.raw ?? tok.text ?? "")}</span>;
  }
}

/** The block tokens of an answer (or of a list item / quote) as React elements. */
export function renderTokens(tokens: Tk[], keyPrefix = "b", links?: LinkCtx): ReactNode[] {
  const out: ReactNode[] = [];
  tokens.forEach((t, i) => {
    const node = renderBlock(t, `${keyPrefix}${i}`, links);
    if (node !== null) out.push(node);
  });
  return out;
}

function renderBlock(t: Tk, key: string, links?: LinkCtx): ReactNode {
  const tok = t as Tokens.Generic;
  switch (t.type) {
    case "space":
    case "def":
      return null;
    case "paragraph":
      return (
        <p key={key} className="m-0">
          {renderInline(tok.tokens, key, links)}
        </p>
      );
    case "text":
      // A bare text block (inside a list item or quote): inline content.
      return (
        <span key={key}>
          {tok.tokens ? renderInline(tok.tokens, key, links) : leafNodes(tok.text as string, links, key)}
        </span>
      );
    case "checkbox":
      // A task item's box, as a glyph in text, never an <input>.
      return <span key={key}>{tok.checked ? "☑ " : "☐ "}</span>;
    case "heading":
      // Answer headings are emphasis, not page structure: no h1–h6 inside the transcript.
      return (
        <p key={key} className="m-0 font-semibold">
          {renderInline(tok.tokens, key)}
        </p>
      );
    case "code": {
      const raw = String(tok.raw ?? "");
      const lang = typeof tok.lang === "string" ? tok.lang : undefined;
      const fenced = tok.codeBlockStyle !== "indented";
      return <CodeBlock key={key} code={String(tok.text ?? "")} lang={lang} closed={isClosedFence(raw, fenced)} />;
    }
    case "blockquote":
      return (
        <blockquote key={key} className="m-0 flex flex-col gap-2 border-l-2 border-border pl-3 text-muted-foreground">
          {renderTokens((tok.tokens ?? []) as Tk[], `${key}.`, links)}
        </blockquote>
      );
    case "hr":
      return <hr key={key} className="m-0 border-border" />;
    case "list": {
      const items = (tok.items ?? []) as Tokens.ListItem[];
      const ordered = Boolean(tok.ordered);
      const start = typeof tok.start === "number" ? tok.start : undefined;
      const List = ordered ? "ol" : "ul";
      return (
        <List
          key={key}
          start={ordered ? start : undefined}
          className={`m-0 flex flex-col gap-1 pl-5 ${ordered ? "list-decimal" : "list-disc"}`}
        >
          {items.map((item, j) => (
            <li key={`${key}.${j}`} className="[&>*+*]:mt-1">
              {renderTokens(item.tokens as Tk[], `${key}.${j}.`, links)}
            </li>
          ))}
        </List>
      );
    }
    case "table": {
      const header = (tok.header ?? []) as Tokens.TableCell[];
      const rows = (tok.rows ?? []) as Tokens.TableCell[][];
      const cls = (a: Tokens.TableCell["align"]) => (a ? ALIGN[a] : "text-left");
      return (
        <div key={key} className="overflow-x-auto">
          <table className="border-collapse text-sm">
            <thead>
              <tr>
                {header.map((c, j) => (
                  <th key={j} className={`border border-border px-2 py-1 font-semibold ${cls(c.align)}`}>
                    {renderInline(c.tokens as Tk[], `${key}h${j}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri}>
                  {r.map((c, j) => (
                    <td key={j} className={`border border-border px-2 py-1 ${cls(c.align)}`}>
                      {renderInline(c.tokens as Tk[], `${key}r${ri}c${j}`, links)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    }
    case "html":
      // Never HTML: its text, as text.
      return (
        <p key={key} className="m-0 whitespace-pre-wrap">
          {String(tok.raw ?? tok.text ?? "").trim()}
        </p>
      );
    default:
      return (
        <p key={key} className="m-0 whitespace-pre-wrap">
          {String(tok.raw ?? tok.text ?? "").trim()}
        </p>
      );
  }
}

/** The plain text of tokens (markers stripped), for the screen-reader announcement. */
export function tokensToPlainText(tokens: Tk[]): string {
  const parts: string[] = [];
  const walk = (ts: Tk[] | undefined): void => {
    for (const t of ts ?? []) {
      const tok = t as Tokens.Generic;
      if (t.type === "code") parts.push(String(tok.text ?? ""));
      else if (t.type === "br" || t.type === "space") parts.push(" ");
      else if (t.type === "list") for (const item of (tok.items ?? []) as Tokens.ListItem[]) walk(item.tokens as Tk[]);
      else if (t.type === "table") {
        for (const c of (tok.header ?? []) as Tokens.TableCell[]) walk(c.tokens as Tk[]);
        for (const r of (tok.rows ?? []) as Tokens.TableCell[][]) for (const c of r) walk(c.tokens as Tk[]);
      } else if (tok.tokens) {
        walk(tok.tokens as Tk[]);
        parts.push(" ");
      } else parts.push(String(tok.text ?? ""));
    }
  };
  walk(tokens);
  return parts.join("").replace(/\s+/g, " ").trim();
}

/** An answer without its Markdown markers, for the screen-reader announcement. */
export function stripMarkdown(text: string): string {
  return tokensToPlainText(marked.lexer(text, { gfm: true }));
}
