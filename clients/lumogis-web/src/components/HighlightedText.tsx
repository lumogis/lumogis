// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Text with parts marked (LUM-1049 chat search). The spans are Unicode code-point offsets, as
// Core sends them, so the text is split with `Array.from` (never `slice`, which counts UTF-16
// units and would cut an emoji in two). Builds React nodes only, never an HTML string.

import { Fragment } from "react";

export interface HighlightSpan {
  start: number;
  end: number;
}

export function HighlightedText({
  text,
  spans,
}: {
  text: string;
  spans: ReadonlyArray<HighlightSpan>;
}): JSX.Element {
  const chars = Array.from(text);
  const valid = spans
    .filter((s) => Number.isInteger(s.start) && Number.isInteger(s.end) && s.start >= 0 && s.end > s.start && s.end <= chars.length)
    .sort((a, b) => a.start - b.start);
  if (valid.length === 0) return <>{text}</>;
  const parts: JSX.Element[] = [];
  let at = 0;
  valid.forEach((s, i) => {
    if (s.start < at) return; // overlaps the previous mark
    if (s.start > at) parts.push(<Fragment key={`t${i}`}>{chars.slice(at, s.start).join("")}</Fragment>);
    parts.push(
      <mark key={`m${i}`} className="lumogis-search-mark rounded-sm bg-accent-soft text-inherit">
        {chars.slice(s.start, s.end).join("")}
      </mark>,
    );
    at = s.end;
  });
  if (at < chars.length) parts.push(<Fragment key="tail">{chars.slice(at).join("")}</Fragment>);
  return <>{parts}</>;
}
