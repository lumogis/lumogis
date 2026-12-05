// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Copy that keeps formatting (LUM-1047). The rendered answer DOM (which never parses model
// HTML: see AnswerText / markdownTokens) is cloned, stripped to a safe subset and written to
// the clipboard as `text/html` next to the Markdown source as `text/plain`. No second
// Markdown renderer, no `marked`/DOMPurify.
//
// Safe by construction: every attribute is dropped except an `http(s)` href and the table
// spans; images, scripts, styles, frames, media and form controls are removed. A hostile
// answer therefore cannot put a tracking image, an event handler or a `javascript:` link on
// the clipboard. Accepted residual: an `http(s)` link keeps its href, so
// `[docs.example.com](https://evil.test)` pastes as that text linked to evil.test. The answer
// on screen has the same property, so Copy adds no new risk.

const REMOVE = "button, svg, script, style, img, video, audio, iframe, object, embed, input, textarea, select, [aria-hidden='true']";

const KEEP_ATTRS: Record<string, readonly string[]> = {
  a: ["href"],
  td: ["colspan", "rowspan"],
  th: ["colspan", "rowspan"],
  ol: ["start"],
};

const MONO = "font-family:ui-monospace,SFMono-Regular,Menlo,monospace";

const STYLES: Record<string, string> = {
  table: "border-collapse:collapse",
  th: "border:1px solid #999;padding:4px 8px;text-align:left;vertical-align:top",
  td: "border:1px solid #999;padding:4px 8px;text-align:left;vertical-align:top",
  pre: `${MONO};white-space:pre-wrap;background:#f5f5f5;padding:8px`,
  blockquote: "border-left:3px solid #ccc;margin:0;padding-left:12px",
};

function isWebLink(href: string | null): boolean {
  if (href === null) return false;
  try {
    const u = new URL(href);
    return u.protocol === "http:" || u.protocol === "https:";
  } catch {
    return false;
  }
}

/** Paste-safe HTML for the rendered answer under `el`. */
export function answerHtmlFrom(el: HTMLElement): string {
  const clone = el.cloneNode(true) as HTMLElement;
  clone.querySelectorAll(REMOVE).forEach((n) => n.remove());
  // Answer headings are bold paragraphs on screen (markdownTokens: no h1-h6 in the transcript),
  // and the paste mirrors that: classes are about to be stripped, so keep the emphasis as <strong>.
  clone.querySelectorAll("p.font-semibold").forEach((p) => {
    const strong = document.createElement("strong");
    strong.append(...Array.from(p.childNodes));
    p.append(strong);
  });
  // An `a` without a web href is unwrapped to its text.
  clone.querySelectorAll("a").forEach((a) => {
    if (!isWebLink(a.getAttribute("href"))) a.replaceWith(...Array.from(a.childNodes));
  });
  clone.querySelectorAll("*").forEach((node) => {
    const tag = node.tagName.toLowerCase();
    const keep = KEEP_ATTRS[tag] ?? [];
    for (const name of Array.from(node.getAttributeNames())) {
      if (!keep.includes(name)) node.removeAttribute(name);
    }
    let style = STYLES[tag];
    // Inline code only: `pre > code` keeps the block's style.
    if (tag === "code" && node.parentElement?.tagName.toLowerCase() !== "pre") style = MONO;
    if (style !== undefined) node.setAttribute("style", style);
  });
  return `<meta charset="utf-8"><div>${clone.innerHTML}</div>`;
}

/** HTML for plain text (your own message): escaped, with line breaks. */
export function plainHtmlFrom(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;")
    .replace(/\n/g, "<br>");
}

// `writeRich` lives with the copy hook (it is a clipboard writer, not chat code); re-exported
// here for the rich-copy callers and tests.
export { writeRich } from "../../hooks/useCopyToClipboard";
