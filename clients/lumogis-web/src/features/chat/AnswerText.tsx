// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Lumogis's answers, formatted (LUM-993 follow-up, rebuilt on `marked` in LUM-1015).
// Models answer in Markdown. `marked.lexer` turns the text into tokens and
// `markdownTokens.tsx` turns those into React elements: paragraphs, tables, nested
// lists, quotes, code (highlighted once its fence closes) and links. It never
// creates HTML from the text, so nothing in an answer can run as code; links open
// only for http(s); images and HTML show as text. Unfinished syntax while an answer
// streams in simply shows as text.

import { Component, memo, useMemo, type ReactNode, type Ref } from "react";
import { marked, type Token } from "marked";

import { linksKey, planEntryLinks, type EntryRef, type PlannedLink } from "./entryLinks";
import { renderTokens } from "./markdownTokens";

/** `breaks: true` keeps a single newline inside a paragraph as a line break, as before. */
function lexAnswer(text: string): Token[] {
  return marked.lexer(text.replace(/\r\n?/g, "\n"), { gfm: true, breaks: true });
}

let warned = false;

/** One malformed token must not blank the chat page: show the answer as plain text. */
class AnswerTextBoundary extends Component<{ text: string; children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }
  override componentDidCatch(): void {
    if (!warned) {
      warned = true;
      console.warn("Lumogis: an answer could not be formatted; showing it as plain text.");
    }
  }
  override render(): ReactNode {
    if (this.state.failed) return <div className="whitespace-pre-wrap">{this.props.text}</div>;
    return this.props.children;
  }
}

/** Finished blocks never change, so a streamed token re-renders only the last one. */
const Block = memo(function Block({
  token,
  index,
  links,
}: {
  token: Token;
  index: number;
  links?: PlannedLink[];
}): JSX.Element {
  // The leaf counter is made fresh on every render, so it always starts at 0 (LUM-1037).
  const ctx = links !== undefined && links.length > 0 ? { planned: links, leaf: { n: 0 } } : undefined;
  return <>{renderTokens([token], `b${index}.`, ctx)}</>;
}, (a, b) => a.index === b.index && a.token.raw === b.token.raw && linksKey(a.links) === linksKey(b.links));

function Blocks({
  text,
  rootRef,
  entryRefs,
}: {
  text: string;
  rootRef?: Ref<HTMLDivElement>;
  entryRefs?: readonly EntryRef[];
}): JSX.Element {
  const tokens = useMemo(() => lexAnswer(text), [text]);
  // Planned once the answer is final (the page passes no refs while it streams).
  const plan = useMemo(() => planEntryLinks(tokens, entryRefs ?? []), [tokens, entryRefs]);
  return (
    <div ref={rootRef} className="flex flex-col gap-3">
      {tokens.map((t, i) => (t.type === "space" ? null : <Block key={i} token={t} index={i} links={plan.get(i)} />))}
    </div>
  );
}

/**
 * `rootRef` (LUM-1047) points at the rendered answer, for rich Copy and Read aloud. It is a
 * plain prop, not `ref`: the repo is on React 18, where `ref` is not a prop of a function
 * component. When the boundary shows its plain-text fallback the ref stays null.
 */
export function AnswerText({
  text,
  rootRef,
  entryRefs,
}: {
  text: string;
  rootRef?: Ref<HTMLDivElement>;
  /** LUM-1037: names Core sent for this answer; links are placed in plain text only. */
  entryRefs?: readonly EntryRef[];
}): JSX.Element {
  return (
    <AnswerTextBoundary text={text}>
      <Blocks text={text} rootRef={rootRef} entryRefs={entryRefs} />
    </AnswerTextBoundary>
  );
}
