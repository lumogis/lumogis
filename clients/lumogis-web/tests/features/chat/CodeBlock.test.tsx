// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// CodeBlock (LUM-1015): plain first, colours once the highlighter loads and the
// fence is closed, copy of the exact code, and an untrusted language never
// reaching an attribute.

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AnswerText } from "../../../src/features/chat/AnswerText";
import { CodeBlock, MAX_HIGHLIGHT_CHARS } from "../../../src/features/chat/CodeBlock";
import { resetHighlighterForTests } from "../../../src/features/chat/highlight";
import * as highlightModule from "../../../src/features/chat/highlight";

describe("CodeBlock", () => {
  beforeEach(() => resetHighlighterForTests());
  afterEach(() => vi.restoreAllMocks());

  it("shows plain code first, then colours a registered language", async () => {
    const { container } = render(<CodeBlock code={"const x = 1;"} lang="js" closed />);
    expect(container.querySelector("code")).toHaveTextContent("const x = 1;");
    await waitFor(() => expect(container.querySelector("[class*='lumogis-hljs-keyword']")).not.toBeNull());
    expect(container.querySelector("code")).toHaveTextContent("const x = 1;");
  });

  it("leaves an unknown language plain and puts none of it in an attribute", async () => {
    const evil = 'x" onmouseover="alert(1)';
    const { container } = render(<CodeBlock code="a = 1" lang={evil} closed />);
    await act(async () => {
      await highlightModule.loadHighlighter();
    });
    expect(container.querySelector("[class*='lumogis-hljs']")).toBeNull();
    expect(container.innerHTML).not.toContain("onmouseover");
    expect(container.querySelector("code")).not.toHaveAttribute("aria-label");
  });

  it("does not colour an open fence, nor a block over the size limit", async () => {
    const load = vi.spyOn(highlightModule, "loadHighlighter");
    render(<CodeBlock code="x = 1" lang="python" closed={false} />);
    render(<CodeBlock code={"x".repeat(MAX_HIGHLIGHT_CHARS + 1)} lang="python" closed />);
    expect(load).not.toHaveBeenCalled();
  });

  it("colours a block once its closing fence arrives", async () => {
    const load = vi.spyOn(highlightModule, "loadHighlighter");
    const { container, rerender } = render(<AnswerText text={"```python\ndef f():\n    return 1"} />);
    expect(load).not.toHaveBeenCalled();
    rerender(<AnswerText text={"```python\ndef f():\n    return 1\n```"} />);
    await waitFor(() => expect(container.querySelector("[class*='lumogis-hljs-keyword']")).not.toBeNull());
    expect(load).toHaveBeenCalled();
  });

  it("stays plain, and warns once, when the highlighter chunk fails to load", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(highlightModule, "loadHighlighter").mockImplementation(async () => {
      console.warn("Lumogis: the code highlighter could not load; code stays plain.");
      return null;
    });
    const { container } = render(<CodeBlock code="x = 1" lang="python" closed />);
    await act(async () => {});
    expect(container.querySelector("[class*='lumogis-hljs']")).toBeNull();
    expect(warn).toHaveBeenCalledTimes(1);
  });

  it("copies the exact code and shows Copied for two seconds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<CodeBlock code={"a\nb"} closed />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy code" }));
    });
    expect(writeText).toHaveBeenCalledWith("a\nb");
    expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(2100);
    });
    expect(screen.getByRole("button", { name: "Copy code" })).toBeInTheDocument();
    vi.useRealTimers();
  });
});
