// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { EDIT_KEEPS_BOTH_COPY, EditQuestion } from "../../../src/features/chat/EditQuestion";

describe("EditQuestion", () => {
  it("opens focused with the text and the data-slot", () => {
    const { container } = render(
      <EditQuestion initialText="What is my deductible?" showWarning={false} onSend={vi.fn()} onCancel={vi.fn()} />,
    );
    const box = screen.getByRole("textbox");
    expect(box).toHaveValue("What is my deductible?");
    expect(box).toHaveFocus();
    expect(container.querySelector('[data-slot="edit-question"]')).not.toBeNull();
  });

  it("Send posts the trimmed text; empty text disables it", () => {
    const onSend = vi.fn();
    render(<EditQuestion initialText="hi" showWarning={false} onSend={onSend} onCancel={vi.fn()} />);
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "  new question  " } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(onSend).toHaveBeenCalledWith("new question");
    fireEvent.change(box, { target: { value: "   " } });
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("Cancel and Esc cancel; Esc does not reach a document listener", () => {
    const onCancel = vi.fn();
    const onDoc = vi.fn();
    document.addEventListener("keydown", onDoc);
    render(<EditQuestion initialText="hi" showWarning={false} onSend={vi.fn()} onCancel={onCancel} />);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(2);
    expect(onDoc).not.toHaveBeenCalled();
    document.removeEventListener("keydown", onDoc);
  });

  it("shows the warning only when asked", () => {
    const { rerender } = render(<EditQuestion initialText="a" showWarning onSend={vi.fn()} onCancel={vi.fn()} />);
    expect(screen.getByText("Replies after this message will be replaced.")).toBeInTheDocument();
    rerender(<EditQuestion initialText="a" showWarning={false} onSend={vi.fn()} onCancel={vi.fn()} />);
    expect(screen.queryByText("Replies after this message will be replaced.")).toBeNull();
  });

  it("LUM-1014: a custom warning replaces the default text", () => {
    render(<EditQuestion initialText="a" showWarning warning={EDIT_KEEPS_BOTH_COPY} onSend={vi.fn()} onCancel={vi.fn()} />);
    expect(screen.getByText(EDIT_KEEPS_BOTH_COPY)).toBeInTheDocument();
    expect(screen.queryByText("Replies after this message will be replaced.")).toBeNull();
  });
});
