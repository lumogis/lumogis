// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — `FollowUps` (LUM-1041): a named group of buttons; keyboard activation is
// told apart from a tap by a real Enter/Space press, not by `detail === 0`.

import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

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

  // LUM-1047 fix pass 2: a tap sends; press and hold arms at 500 ms (pressed look, pencil),
  // then letting go puts the text in the box. Nothing a hold does ever sends.
  describe("hold to edit", () => {
    afterEach(() => vi.useRealTimers());
    const setup = () => {
      vi.useFakeTimers();
      const onPick = vi.fn();
      const onEdit = vi.fn();
      render(<FollowUps items={["When is it due?"]} onPick={onPick} onEdit={onEdit} />);
      return { onPick, onEdit, btn: screen.getByRole("button", { name: "When is it due?" }) };
    };
    const advance = (ms: number) => act(() => void vi.advanceTimersByTime(ms));

    it("a touch hold arms with a visible cue, then commits on touchend with no click", () => {
      const { onPick, onEdit, btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "touch" });
      advance(500);
      expect(onEdit).not.toHaveBeenCalled();
      expect(btn).toHaveAttribute("data-armed", "true");
      expect(btn.querySelector("svg.lucide-pencil")).not.toBeNull();
      fireEvent.pointerUp(btn, { pointerType: "touch" });
      expect(fireEvent.touchEnd(btn)).toBe(false); // default prevented: no synthesised click
      expect(onEdit).toHaveBeenCalledTimes(1);
      expect(onEdit).toHaveBeenCalledWith("When is it due?", "touch");
      fireEvent.click(btn); // a stray click that slipped through
      expect(onPick).not.toHaveBeenCalled();
      expect(onEdit).toHaveBeenCalledTimes(1);
    });

    it("a release before 500 ms sends and never shows the cue", () => {
      const { onPick, onEdit, btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "touch" });
      advance(450);
      expect(btn).not.toHaveAttribute("data-armed");
      fireEvent.pointerUp(btn, { pointerType: "touch" });
      expect(fireEvent.touchEnd(btn)).toBe(true);
      fireEvent.click(btn);
      expect(onPick).toHaveBeenCalledTimes(1);
      expect(onEdit).not.toHaveBeenCalled();
    });

    it("the context menu is kept for a mouse and suppressed for touch", () => {
      const { btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "mouse", button: 0 });
      expect(fireEvent.contextMenu(btn)).toBe(true);
      fireEvent.pointerDown(btn, { pointerType: "touch" });
      expect(fireEvent.contextMenu(btn)).toBe(false);
    });

    it("a mouse hold commits on its click", () => {
      const { onPick, onEdit, btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "mouse", button: 0 });
      advance(500);
      expect(btn).toHaveAttribute("data-armed", "true");
      fireEvent.pointerUp(btn, { pointerType: "mouse", button: 0 });
      fireEvent.click(btn);
      expect(onEdit).toHaveBeenCalledWith("When is it due?", "mouse");
      expect(onPick).not.toHaveBeenCalled();
    });

    it("a pen hold with no touch events (a desktop pen) commits on its click", () => {
      const { onPick, onEdit, btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "pen" });
      advance(500);
      fireEvent.pointerUp(btn, { pointerType: "pen" });
      fireEvent.click(btn);
      expect(onEdit).toHaveBeenCalledWith("When is it due?", "pen");
      expect(onPick).not.toHaveBeenCalled();
    });

    it("a right-button hold does nothing", () => {
      const { onEdit, btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "mouse", button: 2 });
      advance(600);
      expect(btn).not.toHaveAttribute("data-armed");
      expect(onEdit).not.toHaveBeenCalled();
    });

    it("a short tap still sends", () => {
      const { onPick, onEdit, btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "touch" });
      advance(200);
      fireEvent.pointerUp(btn, { pointerType: "touch" });
      fireEvent.click(btn);
      expect(onPick).toHaveBeenCalledWith("When is it due?", false);
      expect(onEdit).not.toHaveBeenCalled();
    });

    it("a pointercancel after a hold does not swallow the next tap", () => {
      const { onPick, onEdit, btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "touch" });
      advance(500);
      fireEvent.pointerCancel(btn, { pointerType: "touch" });
      expect(btn).not.toHaveAttribute("data-armed");
      fireEvent.pointerDown(btn, { pointerType: "touch" });
      fireEvent.pointerUp(btn, { pointerType: "touch" });
      fireEvent.click(btn);
      expect(onPick).toHaveBeenCalledTimes(1);
      expect(onEdit).not.toHaveBeenCalled();
    });

    it("keyboard activation sends even after a held mouse left the button", () => {
      const { onPick, onEdit, btn } = setup();
      fireEvent.pointerDown(btn, { pointerType: "mouse", button: 0 });
      advance(500);
      fireEvent.pointerLeave(btn, { pointerType: "mouse" });
      fireEvent.keyDown(btn, { key: "Enter" });
      fireEvent.click(btn);
      expect(onPick).toHaveBeenCalledWith("When is it due?", true);
      expect(onEdit).not.toHaveBeenCalled();
    });
  });
});
