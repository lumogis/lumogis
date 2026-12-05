// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One code block in an answer (LUM-1015): plain `<pre><code>` first, syntax
// colours when the highlighter chunk has loaded, and a Copy button. The fence's
// language is untrusted text: it only reaches the highlighter's registered-name
// lookup and is never written into an attribute unless it is a registered name.

import { useEffect, useState, type ReactNode } from "react";

import { Button } from "../../components/Button";
import { useCopyToClipboard } from "../../hooks/useCopyToClipboard";

import "./chat-code.css";
import { highlightToReact, loadHighlighter } from "./highlight";

/** Past this size a block stays plain: bounds highlighter work on hostile text. */
export const MAX_HIGHLIGHT_CHARS = 20_000;

export interface CodeBlockProps {
  code: string;
  /** The fence's info string, as written (untrusted). */
  lang?: string;
  /** The closing fence has arrived. An open fence is not highlighted while it streams. */
  closed: boolean;
}

export function CodeBlock({ code, lang, closed }: CodeBlockProps): JSX.Element {
  const { copied, copy } = useCopyToClipboard();
  const [colored, setColored] = useState<{ code: string; nodes: ReactNode[]; lang: string } | null>(null);

  const wanted = closed && code.length <= MAX_HIGHLIGHT_CHARS && (lang ?? "").trim() !== "";
  useEffect(() => {
    if (!wanted) return;
    let alive = true;
    void loadHighlighter().then((h) => {
      if (!alive || !h) return;
      const name = (lang ?? "").trim().split(/\s+/)[0] ?? "";
      if (!name || !h.registered(name)) return;
      try {
        setColored({ code, nodes: highlightToReact(h.highlight(name, code)), lang: name.toLowerCase() });
      } catch {
        /* stays plain */
      }
    });
    return () => {
      alive = false;
    };
  }, [wanted, lang, code]);

  const shown = colored && colored.code === code ? colored : null;
  return (
    <div className="group/code relative">
      <pre className="m-0 overflow-x-auto rounded-lg bg-muted p-3 pr-16 font-mono text-xs leading-5 whitespace-pre">
        <code aria-label={shown ? `${shown.lang} code` : undefined}>{shown ? shown.nodes : code}</code>
      </pre>
      <Button
        type="button"
        variant="secondary"
        size="sm"
        className="absolute top-1.5 right-1.5 h-auto px-1.5 py-0.5 text-xs"
        onClick={() => void copy(code)}
      >
        {copied ? "Copied" : "Copy code"}
      </Button>
    </div>
  );
}
