// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { RatingButtons } from "../../../src/features/chat/RatingButtons";

describe("RatingButtons", () => {
  it("aria-pressed reflects the value", () => {
    const { rerender } = render(<RatingButtons value="up" busy={false} onChange={() => {}} />);
    expect(screen.getByRole("button", { name: "Good answer" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Bad answer" })).toHaveAttribute("aria-pressed", "false");
    rerender(<RatingButtons value={null} busy={false} onChange={() => {}} />);
    expect(screen.getByRole("button", { name: "Good answer" })).toHaveAttribute("aria-pressed", "false");
  });

  it("tapping up when unrated sends up", () => {
    const onChange = vi.fn();
    render(<RatingButtons value={null} busy={false} onChange={onChange} />);
    fireEvent.click(screen.getByRole("button", { name: "Good answer" }));
    expect(onChange).toHaveBeenCalledWith("up");
  });

  it("tapping the active thumb clears the rating", () => {
    const onChange = vi.fn();
    render(<RatingButtons value="down" busy={false} onChange={onChange} />);
    fireEvent.click(screen.getByRole("button", { name: "Bad answer" }));
    expect(onChange).toHaveBeenCalledWith(null);
  });

  it("tapping down when up sends down", () => {
    const onChange = vi.fn();
    render(<RatingButtons value="up" busy={false} onChange={onChange} />);
    fireEvent.click(screen.getByRole("button", { name: "Bad answer" }));
    expect(onChange).toHaveBeenCalledWith("down");
  });

  it("busy disables both", () => {
    render(<RatingButtons value={null} busy onChange={() => {}} />);
    expect(screen.getByRole("button", { name: "Good answer" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Bad answer" })).toBeDisabled();
  });
});
