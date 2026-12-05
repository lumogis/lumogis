// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — `FollowUps` (LUM-1041): a named group of buttons; keyboard activation is
// told apart from a tap by a real Enter/Space press, not by `detail === 0`.

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { FollowUps } from "../../../src/features/chat/FollowUps";

describe("FollowUps", () => {
  it("renders a named group with one button per item, named by its text", () => {
    render(<FollowUps items={["What does it cover?", "When is it due?"]} onPick={() => {}} />);
    const group = screen.getByRole("group", { name: "Suggested follow-ups" });
    expect(group).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "What does it cover?" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "When is it due?" })).toBeInTheDocument();
    expect(group).not.toHaveAttribute("aria-live");
  });

  it("a click (also with detail 0) is not keyboard; Enter or Space then click is", () => {
    const onPick = vi.fn();
    render(<FollowUps items={["Why?"]} onPick={onPick} />);
    const btn = screen.getByRole("button", { name: "Why?" });
    fireEvent.click(btn);
    fireEvent.click(btn, { detail: 0 });
    fireEvent.keyDown(btn, { key: "Enter" });
    fireEvent.click(btn);
    fireEvent.click(btn);
    fireEvent.keyDown(btn, { key: " " });
    fireEvent.click(btn);
    expect(onPick.mock.calls).toEqual([
      ["Why?", false],
      ["Why?", false],
      ["Why?", true],
      ["Why?", false],
      ["Why?", true],
    ]);
  });

  it("renders a 100-character item whole, with no line clamp", () => {
    const long = `${"x".repeat(98)}?`.padEnd(100, "y");
    render(<FollowUps items={[long]} onPick={() => {}} />);
    const span = screen.getByText(long);
    expect(span.className).not.toMatch(/line-clamp|truncate/);
  });

  it("renders nothing for an empty list", () => {
    const { container } = render(<FollowUps items={[]} onPick={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });
});
