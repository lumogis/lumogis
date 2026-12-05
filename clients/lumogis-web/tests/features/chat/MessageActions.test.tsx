// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { MessageActions, type MessageActionsProps } from "../../../src/features/chat/MessageActions";

function props(over: Partial<MessageActionsProps> = {}): MessageActionsProps {
  return {
    role: "assistant",
    canCopy: false,
    onCopy: vi.fn(),
    canRegenerate: false,
    regenerateLabel: "Regenerate",
    onRegenerate: vi.fn(),
    canEdit: false,
    onEdit: vi.fn(),
    canContinue: false,
    onContinue: vi.fn(),
    cutOff: false,
    copied: false,
    ...over,
  };
}

describe("MessageActions", () => {
  it("renders nothing when nothing is allowed", () => {
    const { container } = render(<MessageActions {...props()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders only the buttons whose flags are true", () => {
    render(<MessageActions {...props({ canCopy: true, canRegenerate: true })} />);
    expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Regenerate" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
    expect(screen.queryByText("Cut off")).toBeNull();
  });

  it("clicks call their handlers", () => {
    const p = props({ role: "user", canEdit: true, canRegenerate: true, regenerateLabel: "Retry", canContinue: true, canCopy: true });
    render(<MessageActions {...p} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(p.onEdit).toHaveBeenCalledTimes(1);
    expect(p.onRegenerate).toHaveBeenCalledTimes(1);
    expect(p.onContinue).toHaveBeenCalledTimes(1);
    expect(p.onCopy).toHaveBeenCalledTimes(1);
  });

  it("Copy reads Copied when copied", () => {
    render(<MessageActions {...props({ canCopy: true, copied: true })} />);
    expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
  });

  it("a cut-off answer shows the badge and Continue", () => {
    render(<MessageActions {...props({ cutOff: true, canContinue: true, canRegenerate: true, regenerateLabel: "Retry" })} />);
    expect(screen.getByText("Cut off")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Continue" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("answer row shows icon buttons with accessible names", () => {
    const readAloud = { available: true, speaking: false, onToggle: vi.fn() };
    const rating = { value: null, busy: false, onChange: vi.fn() };
    const { rerender } = render(
      <MessageActions {...props({ canCopy: true, canRegenerate: true, modelText: "Local · Mock A" })} />,
    );
    for (const name of ["Copy", "Regenerate", "More actions"]) {
      expect(screen.getByRole("button", { name })).toBeInTheDocument();
    }
    expect(screen.queryByRole("button", { name: "Read aloud" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Good answer" })).toBeNull();
    rerender(
      <MessageActions
        {...props({ canCopy: true, canRegenerate: true, modelText: "Local · Mock A", readAloud, rating })}
      />,
    );
    expect(screen.getByRole("button", { name: "Read aloud" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Good answer" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Bad answer" })).toBeInTheDocument();
    // Unavailable (no on-device voice): the button is absent, not disabled.
    rerender(<MessageActions {...props({ canCopy: true, readAloud: { ...readAloud, available: false } })} />);
    expect(screen.queryByRole("button", { name: "Read aloud" })).toBeNull();
  });

  it("Read aloud toggles to Stop reading while speaking", () => {
    const onToggle = vi.fn();
    render(<MessageActions {...props({ readAloud: { available: true, speaking: true, onToggle } })} />);
    const stop = screen.getByRole("button", { name: "Stop reading" });
    expect(stop).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(stop);
    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it("Copied and Couldn't copy names", () => {
    const { rerender } = render(<MessageActions {...props({ canCopy: true, copied: true })} />);
    expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
    rerender(<MessageActions {...props({ canCopy: true, copyFailed: true })} />);
    expect(screen.getByRole("button", { name: "Couldn't copy" })).toBeInTheDocument();
  });

  it("More actions lists the model and Fork from here", async () => {
    const onFork = vi.fn();
    render(<MessageActions {...props({ canFork: true, onFork, modelText: "Local · Mock A" })} />);
    await userEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(await screen.findByTestId("answer-model")).toHaveTextContent("Answered by Local · Mock A");
    await userEvent.click(screen.getByRole("menuitem", { name: "Fork from here" }));
    expect(onFork).toHaveBeenCalledTimes(1);
  });

  it("has no More actions when there is neither a model nor Fork", () => {
    render(<MessageActions {...props({ canCopy: true })} />);
    expect(screen.queryByRole("button", { name: "More actions" })).toBeNull();
  });

  it("your row has Copy and Edit, hidden until hover or reveal; touch taps need the reveal", () => {
    const { rerender } = render(<MessageActions {...props({ role: "user", canCopy: true, canEdit: true })} />);
    const row = screen.getByTestId("message-actions");
    expect(row.className).toContain("opacity-0");
    expect(row.className).toContain("pointer-coarse:pointer-events-none");
    expect(row).toHaveAttribute("data-revealed", "false");
    expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    rerender(<MessageActions {...props({ role: "user", canCopy: true, canEdit: true, revealed: true })} />);
    expect(screen.getByTestId("message-actions")).toHaveAttribute("data-revealed", "true");
  });

  it("an unsent question keeps Retry visible and tappable", () => {
    render(
      <MessageActions {...props({ role: "user", canRegenerate: true, regenerateLabel: "Retry", unsent: true })} />,
    );
    const row = screen.getByTestId("message-actions");
    expect(row.className).not.toContain("opacity-0");
    expect(row.className).not.toContain("pointer-events-none");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("an answer's row is always visible", () => {
    render(<MessageActions {...props({ canCopy: true })} />);
    expect(screen.getByTestId("message-actions").className).toContain("opacity-100");
  });

  it("LUM-1014: the answerBranch slot renders, and nothing at all when nothing is on", () => {
    const { container, rerender } = render(<MessageActions {...props({ answerBranch: <span>2/3 switcher</span> })} />);
    expect(screen.getByText("2/3 switcher")).toBeInTheDocument();
    rerender(<MessageActions {...props()} />);
    expect(container).toBeEmptyDOMElement();
  });
});
