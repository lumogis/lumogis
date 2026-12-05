// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the line under an answer: "Searches and tools used" (LUM-1013). W9. The model label
// moved into the answer's "More actions" menu (LUM-1047).

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { MessageStep } from "../../../src/api/chat";
import { AnswerFooter } from "../../../src/features/chat/AnswerFooter";

const steps: MessageStep[] = [
  { kind: "documents", label: "Searched your documents", count: 3 },
  { kind: "tool", label: "Searched your files", write: false, ran: true },
  { kind: "tool", label: "Read a file", write: false, ran: false },
];

describe("AnswerFooter (W9)", () => {
  it("shows a collapsed steps disclosure that opens to a list", async () => {
    const user = userEvent.setup();
    render(<AnswerFooter steps={steps} />);
    expect(screen.queryByTestId("answer-model")).toBeNull();

    const button = screen.getByRole("button", { name: "Searches and tools used" });
    const list = screen.getByTestId("answer-steps");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveAttribute("aria-controls", list.id);
    expect(list).toHaveAttribute("hidden");

    await user.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(list.tagName).toBe("OL");
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Searched your documents: 3 found",
      "Searched your files",
      "Read a file (not run)",
    ]);
  });

  it("returns null without steps", () => {
    const { container } = render(<AnswerFooter steps={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("is not a live region", () => {
    render(<AnswerFooter steps={steps} />);
    expect(screen.getByTestId("answer-footer").querySelector("[aria-live], [role='status'], [role='alert']")).toBeNull();
  });
});
