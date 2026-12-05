// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 W2 — ChatComposer with attachments: a message may be only files, and the
// chips and the paperclip render where the chat page puts them.

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ChatComposer } from "../../src/components/ChatComposer";

describe("ChatComposer attachments (LUM-1017 W2)", () => {
  it("Send is enabled with empty text when a file is attached, and submits", async () => {
    const onSubmit = vi.fn();
    render(<ChatComposer value="" onChange={() => {}} onSubmit={onSubmit} attachmentCount={1} />);
    const send = screen.getByRole("button", { name: "Send" });
    expect(send).toBeEnabled();
    await userEvent.click(send);
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("Enter submits an attachment-only message the same way", async () => {
    const onSubmit = vi.fn();
    render(<ChatComposer value="" onChange={() => {}} onSubmit={onSubmit} attachmentCount={2} />);
    await userEvent.type(screen.getByRole("textbox"), "{Enter}");
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("with no text and no attachment, Send stays disabled and Enter does nothing (unchanged)", async () => {
    const onSubmit = vi.fn();
    render(<ChatComposer value="  " onChange={() => {}} onSubmit={onSubmit} attachmentCount={0} />);
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox"), "{Enter}");
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("attachments never override the page's own refusals", () => {
    render(<ChatComposer value="" onChange={() => {}} onSubmit={() => {}} attachmentCount={1} sendDisabled />);
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("renders the attachments slot above the textarea and the attach button in the bottom row", () => {
    render(
      <ChatComposer
        value=""
        onChange={() => {}}
        onSubmit={() => {}}
        attachmentsSlot={<ul aria-label="chips" />}
        attachButton={<button type="button">Attach</button>}
        modelSlot={<span>model</span>}
      />,
    );
    const chips = screen.getByRole("list", { name: "chips" });
    const box = screen.getByRole("textbox");
    expect(chips.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const attach = screen.getByRole("button", { name: "Attach" });
    const model = screen.getByText("model");
    // The paperclip sits left of the model chip.
    expect(attach.compareDocumentPosition(model) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
