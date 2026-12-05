// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// AnswerText (LUM-993 follow-up): Lumogis's Markdown answers shown formatted,
// never as HTML, links only for http(s).

import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AnswerText } from "../../../src/features/chat/AnswerText";

describe("AnswerText", () => {
  it("formats bold, italics and inline code instead of showing the markers", () => {
    const { container } = render(<AnswerText text="He quoted **2,400** for the *garage* roof, see `quote.pdf`." />);
    expect(container.textContent).toBe("He quoted 2,400 for the garage roof, see quote.pdf.");
    expect(container.querySelector("strong")).toHaveTextContent("2,400");
    expect(container.querySelector("em")).toHaveTextContent("garage");
    expect(container.querySelector("code")).toHaveTextContent("quote.pdf");
  });

  it("makes paragraphs, bullet and numbered lists, and code blocks", () => {
    const text = [
      "Three notes:",
      "",
      "1. A session note.",
      "2. A roofer quote,",
      "   with no amount.",
      "",
      "- one",
      "- two",
      "",
      "```",
      "let x = 1;",
      "```",
    ].join("\n");
    const { container } = render(<AnswerText text={text} />);
    const ol = container.querySelector("ol")!;
    expect(within(ol).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "A session note.",
      // A single newline inside an item stays a line break (breaks: true), as in a paragraph.
      "A roofer quote,with no amount.",
    ]);
    expect(ol.querySelectorAll("li br")).toHaveLength(1);
    expect(within(container.querySelector("ul")!).getAllByRole("listitem")).toHaveLength(2);
    expect(container.querySelector("pre")).toHaveTextContent("let x = 1;");
    expect(screen.getByText("Three notes:").closest("p")).not.toBeNull();
  });

  it("keeps headings in an answer as bold lines, not page headings", () => {
    render(<AnswerText text={"## Summary\nAll good."} />);
    expect(screen.queryByRole("heading")).toBeNull();
    expect(screen.getByText("Summary")).toBeInTheDocument();
  });

  it("opens http(s) links in a new tab and drops any other link target", () => {
    render(<AnswerText text="[docs](https://example.org/a) and [bad](javascript:alert(1)) and [data](data:text/html,x)" />);
    const link = screen.getByRole("link", { name: "docs" });
    expect(link).toHaveAttribute("href", "https://example.org/a");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.getByText("bad").closest("a")).toBeNull();
  });

  it("never turns text into HTML", () => {
    const { container } = render(<AnswerText text={'<img src=x onerror="alert(1)"> **<b>hi</b>**'} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toContain('<img src=x onerror="alert(1)">');
  });

  it("shows unfinished syntax while an answer streams in as plain text", () => {
    const { container } = render(<AnswerText text={"It costs **2,4"} />);
    expect(container.textContent).toBe("It costs **2,4");
    const fence = render(<AnswerText text={"```\nlet x"} />);
    expect(fence.container.querySelector("pre")).toHaveTextContent("let x");
  });

  it("renders a GFM table in a scroll container, with column alignment", () => {
    const { container } = render(<AnswerText text={"| Item | Cost |\n|:--|--:|\n| Roof | 2,400 |"} />);
    const table = container.querySelector("table")!;
    expect(table.parentElement).toHaveClass("overflow-x-auto");
    const th = container.querySelectorAll("th");
    expect(th[0]).toHaveTextContent("Item");
    expect(th[0]).toHaveClass("text-left");
    expect(th[1]).toHaveClass("text-right");
    expect(container.querySelector("td")).toHaveTextContent("Roof");
  });

  it("nests lists three deep and keeps an ordered list's start", () => {
    const text = "3. three\n4. four\n   - a\n     1. deep\n";
    const { container } = render(<AnswerText text={text} />);
    const ol = container.querySelector("ol")!;
    expect(ol).toHaveAttribute("start", "3");
    expect(ol.querySelector("ul ol")).not.toBeNull();
  });

  it("renders a blockquote with inline formatting and an hr", () => {
    const { container } = render(<AnswerText text={"> a **bold** quote\n\n---\n\nafter"} />);
    expect(container.querySelector("blockquote strong")).toHaveTextContent("bold");
    expect(container.querySelector("hr")).not.toBeNull();
  });

  it("shows a heading as a bold paragraph and creates no h1-h6", () => {
    const { container } = render(<AnswerText text="# Title" />);
    expect(container.querySelector("p > strong, p.font-semibold")).toHaveTextContent("Title");
    expect(container.querySelector("h1, h2, h3, h4, h5, h6")).toBeNull();
  });

  it("shows HTML, script and images as text, never as elements", () => {
    const { container } = render(
      <AnswerText text={"<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\n![alt text](https://t.example/p.png)"} />,
    );
    expect(container.querySelector("img, script")).toBeNull();
    expect(container.textContent).toContain("<script>alert(1)</script>");
    expect(container.textContent).toContain("alt text");
  });

  it("puts a link's host in its title", () => {
    render(<AnswerText text="[Official site](https://evil.example/login)" />);
    expect(screen.getByRole("link", { name: "Official site" })).toHaveAttribute("title", "evil.example");
  });

  it("copes with half-written markdown while streaming", () => {
    for (const partial of ["```py\nx = 1", "| a | b |\n|--", "**bold", "- item\n  - sub", "[x](http"]) {
      expect(() => render(<AnswerText text={partial} />)).not.toThrow();
    }
    const { container } = render(<AnswerText text={"```py\nx = 1"} />);
    expect(container.querySelectorAll("pre")).toHaveLength(1);
  });

  it("keeps a single newline as a line break inside a paragraph", () => {
    const { container } = render(<AnswerText text={"line one\nline two"} />);
    expect(container.querySelectorAll("p")).toHaveLength(1);
    expect(container.querySelector("p br")).not.toBeNull();
  });

  it("shows task list items as a glyph, not an input", () => {
    const { container } = render(<AnswerText text={"- [x] done\n- [ ] todo"} />);
    expect(container.querySelector("input")).toBeNull();
    expect(container.textContent).toContain("☑ done");
    expect(container.textContent).toContain("☐ todo");
  });
});

describe("AnswerText failure", () => {
  afterEach(() => vi.restoreAllMocks());

  it("falls back to the plain text, and warns once, when the walker throws", async () => {
    vi.resetModules();
    vi.doMock("../../../src/features/chat/markdownTokens", () => ({
      renderTokens: () => {
        throw new Error("boom");
      },
    }));
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    const { AnswerText: Fresh } = await import("../../../src/features/chat/AnswerText");
    const { container, rerender } = render(<Fresh text="**x** plain" />);
    expect(container.textContent).toBe("**x** plain");
    rerender(<Fresh text="**y** plain" />);
    expect(warn).toHaveBeenCalledTimes(1);
    vi.doUnmock("../../../src/features/chat/markdownTokens");
  });
});
