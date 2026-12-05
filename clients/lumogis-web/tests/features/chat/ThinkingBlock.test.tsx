// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the folded thinking block above an answer (LUM-1013). W6, W7, W8.

import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { setThinkingShown } from "../../../src/design/thinkingShown";
import { ThinkingBlock } from "../../../src/features/chat/ThinkingBlock";

beforeEach(() => {
  localStorage.clear();
});

describe("ThinkingBlock", () => {
  it("is collapsed by default, wired with aria-expanded and aria-controls, and shows plain text when opened (W6)", async () => {
    const user = userEvent.setup();
    render(<ThinkingBlock text={"First **bold** <b>tag</b> [link](http://x.test)"} streaming={false} answerStarted />);
    const button = screen.getByRole("button", { name: "Thought it through" });
    const panel = screen.getByTestId("thinking-text");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveAttribute("aria-controls", panel.id);
    expect(panel.id).not.toBe("");
    expect(panel).toHaveAttribute("hidden");

    await user.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(panel).not.toHaveAttribute("hidden");
    // Plain text: markdown and HTML stay literal, no link or markup is created.
    expect(panel.textContent).toBe("First **bold** <b>tag</b> [link](http://x.test)");
    expect(panel.querySelector("a, b, strong")).toBeNull();

    await user.click(button);
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(panel).toHaveAttribute("hidden");
  });

  it("opens and closes from the keyboard (Enter and Space)", async () => {
    const user = userEvent.setup();
    render(<ThinkingBlock text="hmm" streaming={false} answerStarted />);
    const button = screen.getByRole("button");
    button.focus();
    await user.keyboard("{Enter}");
    expect(button).toHaveAttribute("aria-expanded", "true");
    await user.keyboard(" ");
    expect(button).toHaveAttribute("aria-expanded", "false");
  });

  it("labels by state: Thinking… / Thought it through / Thinking so far (W7)", () => {
    const { rerender } = render(<ThinkingBlock text="hmm" streaming answerStarted={false} />);
    expect(screen.getByRole("button")).toHaveTextContent("Thinking…");
    rerender(<ThinkingBlock text="hmm" streaming answerStarted />);
    expect(screen.getByRole("button")).toHaveTextContent("Thought it through");
    rerender(<ThinkingBlock text="hmm" streaming={false} answerStarted />);
    expect(screen.getByRole("button")).toHaveTextContent("Thought it through");
    // Stopped or failed while still thinking: no answer text.
    rerender(<ThinkingBlock text="hmm" streaming={false} answerStarted={false} />);
    expect(screen.getByRole("button")).toHaveTextContent("Thinking so far");
  });

  it("scrolls inside a bounded panel (W7)", () => {
    render(<ThinkingBlock text="hmm" streaming={false} answerStarted />);
    const panel = screen.getByTestId("thinking-text");
    expect(panel.className).toContain("max-h-64");
    expect(panel.className).toContain("overflow-y-auto");
    expect(panel.className).toContain("whitespace-pre-wrap");
  });

  it("renders nothing for empty or blank text (W7)", () => {
    const { container, rerender } = render(<ThinkingBlock text="" streaming answerStarted={false} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<ThinkingBlock text={"  \n "} streaming={false} answerStarted />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when the member turned the thinking off, and returns when it is turned on (W7)", () => {
    setThinkingShown(false);
    const { container } = render(<ThinkingBlock text="hmm" streaming={false} answerStarted />);
    expect(container).toBeEmptyDOMElement();
    act(() => setThinkingShown(true));
    expect(screen.getByTestId("thinking-block")).toBeInTheDocument();
  });

  it("is not a live region: no aria-live and no status role on or above the text (W8)", () => {
    render(
      <div>
        <ThinkingBlock text="hmm" streaming answerStarted={false} />
      </div>,
    );
    const block = screen.getByTestId("thinking-block");
    for (let el: Element | null = screen.getByTestId("thinking-text"); el !== null; el = el.parentElement) {
      expect(el.hasAttribute("aria-live")).toBe(false);
      expect(el.getAttribute("role")).not.toBe("status");
    }
    expect(block.querySelector("[aria-live], [role='status'], [role='alert']")).toBeNull();
  });
});
