// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Lazy syntax highlighting for answer code blocks (LUM-1015). lowlight turns code
// into a hast tree; this module walks that tree into React text nodes and spans
// that carry only `lumogis-hljs-*` class names, so no HTML is ever created from
// answer text. Six grammars (bash, json, python, javascript with the TypeScript
// aliases, sql, yaml): the bundle budget left no room for ten (LUM-1015 spike). The grammars load as a separate chunk the first time a closed code
// fence appears.

import { createElement, type ReactNode } from "react";

import type { Root, RootContent } from "hast";

export interface Highlighter {
  /** True when `lang` (any case, alias allowed) is a registered grammar. */
  registered(lang: string): boolean;
  /** Highlight `code` as `lang`; the caller has checked `registered(lang)`. */
  highlight(lang: string, code: string): Root;
}

const PREFIX = "lumogis-hljs-";

let loading: Promise<Highlighter | null> | null = null;

/** Load lowlight and the grammars once. Resolves null (and warns once) when the chunk fails. */
export function loadHighlighter(): Promise<Highlighter | null> {
  if (loading) return loading;
  loading = (async () => {
    try {
      const [{ createLowlight }, js, py, bash, json, sql, yaml] = await Promise.all([
        import("lowlight"),
        import("highlight.js/lib/languages/javascript"),
        import("highlight.js/lib/languages/python"),
        import("highlight.js/lib/languages/bash"),
        import("highlight.js/lib/languages/json"),
        import("highlight.js/lib/languages/sql"),
        import("highlight.js/lib/languages/yaml"),
      ]);
      const low = createLowlight();
      low.register({
        javascript: js.default,
        python: py.default,
        bash: bash.default,
        json: json.default,
        sql: sql.default,
        yaml: yaml.default,
      });
      low.registerAlias({
        javascript: ["js", "jsx", "ts", "tsx", "typescript"],
        python: ["py"],
        bash: ["sh", "shell", "zsh"],
        yaml: ["yml"],
      });
      return {
        registered: (lang: string) => low.registered(lang.toLowerCase()),
        highlight: (lang: string, code: string) =>
          low.highlight(lang.toLowerCase(), code, { prefix: PREFIX }),
      };
    } catch {
      console.warn("Lumogis: the code highlighter could not load; code stays plain.");
      return null;
    }
  })();
  return loading;
}

/** Test seam: forget the memoised load. */
export function resetHighlighterForTests(): void {
  loading = null;
}

/** hast → React. Elements and text only; className comes from `properties.className`. */
export function highlightToReact(tree: Root): ReactNode[] {
  const walk = (node: RootContent, key: number): ReactNode => {
    if (node.type === "text") return node.value;
    if (node.type !== "element") return null;
    const cls = node.properties?.className;
    const className = Array.isArray(cls)
      ? cls.filter((c): c is string => typeof c === "string" && c.startsWith(PREFIX)).join(" ")
      : undefined;
    return createElement(
      "span",
      { key, className: className || undefined },
      ...node.children.map((c, i) => walk(c as RootContent, i)),
    );
  };
  return tree.children.map((c, i) => walk(c, i));
}
