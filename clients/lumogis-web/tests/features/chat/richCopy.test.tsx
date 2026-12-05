// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AnswerText } from "../../../src/features/chat/AnswerText";
import { answerHtmlFrom, plainHtmlFrom, writeRich } from "../../../src/features/chat/richCopy";

function htmlOf(text: string): string {
  const { container } = render(<AnswerText text={text} />);
  return answerHtmlFrom(container.firstElementChild as HTMLElement);
}

afterEach(() => {
  Reflect.deleteProperty(globalThis, "ClipboardItem");
  Reflect.deleteProperty(navigator, "clipboard");
});

describe("answerHtmlFrom", () => {
  it("keeps headings, lists and tables, with table borders", () => {
    const html = htmlOf("# T\n\n- a\n- b\n\n|x|y|\n|-|-|\n|1|2|");
    expect(html).toContain("<p><strong>T</strong></p>"); // headings are bold paragraphs, as on screen
    expect(html).toContain("<ul");
    expect(html).toContain("<li><span>a</span></li>");
    expect(html).toContain("<table");
    expect(html).toContain('<td style="border:1px solid #999');
  });

  it("strips controls and attributes", () => {
    const html = htmlOf("text\n\n```js\nconst a = 1;\n```\n");
    expect(html).not.toContain("<button");
    expect(html).not.toContain("<svg");
    expect(html).not.toContain("class=");
    expect(html).not.toContain("data-");
    expect(html).not.toContain("aria-");
    expect(html).toContain('<pre style="font-family:');
  });

  it("a hostile answer stays inert", () => {
    const html = htmlOf("<img src=x onerror=alert(1)>\n\n[a](javascript:alert(1))\n\n<script>alert(1)</script>");
    expect(html).not.toContain("<img");
    expect(html).not.toMatch(/<[^>]*onerror/i); // the escaped TEXT may appear; no tag may carry it
    expect(html).not.toContain("javascript:");
    expect(html).not.toContain("<script");
  });

  it("strips hostile DOM on its own, whatever the renderer did (defence in depth)", () => {
    // AnswerText never creates these elements, so the test above cannot tell whether the
    // serialiser strips them. Feed it a DOM that has them.
    const el = document.createElement("div");
    el.innerHTML =
      '<p onclick="steal()" style="background:url(http://evil.test/x)" data-x="1">hi ' +
      '<img src="http://evil.test/pixel.gif" onerror="steal()"><a href="javascript:steal()" onclick="x()">bad</a> ' +
      '<a href="data:text/html,<b>x</b>">data</a> <a href="https://ok.example/p" target="_blank" onclick="x()">ok</a></p>' +
      '<script>steal()</script><style>p{background:url(x)}</style><iframe src="http://evil.test"></iframe>' +
      '<input value="secret"><svg><circle/></svg><video src="x"></video><button>Copy code</button>';
    const html = answerHtmlFrom(el);
    expect(html).not.toMatch(/<(img|script|style|iframe|input|svg|video|button)\b/i);
    expect(html).not.toMatch(/\son[a-z]+=/i);
    expect(html).not.toContain("javascript:");
    expect(html).not.toContain("data:text");
    expect(html).not.toContain("evil.test");
    expect(html).not.toContain("target=");
    expect(html).toContain('<a href="https://ok.example/p">ok</a>');
    expect(html).toContain("bad"); // an unsafe link keeps its text
  });

  it("keeps only http(s) hrefs", () => {
    expect(htmlOf("[ok](https://example.org)")).toContain('href="https://example.org"');
    const mail = htmlOf("[me](mailto:a@example.org) and [rel](/docs/x)");
    expect(mail).not.toContain("href=");
    expect(mail).toContain("me");
  });
});

describe("plainHtmlFrom", () => {
  it("escapes and keeps line breaks", () => {
    expect(plainHtmlFrom("a<b\nc")).toBe("a&lt;b<br>c");
  });
});

describe("writeRich", () => {
  it("writes one ClipboardItem with both types", async () => {
    const types: string[][] = [];
    class FakeItem {
      constructor(items: Record<string, unknown>) {
        types.push(Object.keys(items));
      }
    }
    Object.defineProperty(globalThis, "ClipboardItem", { value: FakeItem, configurable: true });
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { write, writeText: vi.fn() }, configurable: true });
    await writeRich("<b>x</b>", "x");
    expect(write).toHaveBeenCalledTimes(1);
    expect(types).toEqual([["text/html", "text/plain"]]);
  });

  it("falls back to writeText without ClipboardItem", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await writeRich("<b>x</b>", "x");
    expect(writeText).toHaveBeenCalledWith("x");
  });

  it("falls back to writeText when write is refused", async () => {
    Object.defineProperty(globalThis, "ClipboardItem", { value: class {}, configurable: true });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { write: vi.fn().mockRejectedValue(new Error("no")), writeText },
      configurable: true,
    });
    await writeRich("<b>x</b>", "x");
    expect(writeText).toHaveBeenCalledWith("x");
  });

  it("rejects when both fail", async () => {
    Object.defineProperty(globalThis, "ClipboardItem", { value: class {}, configurable: true });
    Object.defineProperty(navigator, "clipboard", {
      value: { write: vi.fn().mockRejectedValue(new Error("a")), writeText: vi.fn().mockRejectedValue(new Error("b")) },
      configurable: true,
    });
    await expect(writeRich("<b>x</b>", "x")).rejects.toThrow();
  });
});
