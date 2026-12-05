// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { BranchSwitcher } from "../../../src/features/chat/BranchSwitcher";

describe("BranchSwitcher", () => {
  it("shows the position and says it to a screen reader", () => {
    render(<BranchSwitcher index={2} count={3} label="Answer" onPrevious={vi.fn()} onNext={vi.fn()} />);
    expect(screen.getByText("2/3")).toBeInTheDocument();
    expect(screen.getByText("Answer 2 of 3")).toHaveClass("sr-only");
    expect(screen.getByRole("button", { name: "Previous version" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Next version" })).toBeEnabled();
  });

  it("disables previous at 1 and next at the last version, and calls its handlers", () => {
    const onPrevious = vi.fn();
    const onNext = vi.fn();
    const { rerender } = render(<BranchSwitcher index={1} count={2} label="Version" onPrevious={onPrevious} onNext={onNext} />);
    expect(screen.getByText("Version 1 of 2")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Next version" }));
    expect(onNext).toHaveBeenCalledTimes(1);
    rerender(<BranchSwitcher index={2} count={2} label="Version" onPrevious={onPrevious} onNext={onNext} />);
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Previous version" }));
    expect(onPrevious).toHaveBeenCalledTimes(1);
  });

  it("disables both while disabled", () => {
    render(<BranchSwitcher index={2} count={3} label="Version" disabled onPrevious={vi.fn()} onNext={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled();
  });
});
