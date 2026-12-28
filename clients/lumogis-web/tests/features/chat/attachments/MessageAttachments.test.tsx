// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 W6 — the chips on a sent message: a kept file links to its Library page,
// every other state says what happened and has no link.

import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { MessageAttachment } from "../../../../src/api/chatAttachments";
import { MessageAttachments } from "../../../../src/features/chat/attachments/MessageAttachments";

function att(over: Partial<MessageAttachment>): MessageAttachment {
  return { attachment_id: "a1", filename: "letter.pdf", kind: "document", document_id: null, library: "filing", ...over };
}

function renderChips(items: MessageAttachment[]) {
  return render(
    <MemoryRouter>
      <MessageAttachments items={items} />
    </MemoryRouter>,
  );
}

describe("MessageAttachments (LUM-1017 W6)", () => {
  it("renders nothing without attachments", () => {
    const { container } = renderChips([]);
    expect(container).toBeEmptyDOMElement();
  });

  it("a kept file links to its Library document", () => {
    renderChips([att({ library: "kept", document_id: 7 })]);
    const link = screen.getByRole("link", { name: /letter\.pdf/ });
    expect(link).toHaveAttribute("href", "/documents/7");
  });

  it("a kept file the reader cannot open (no document id) is not a link", () => {
    renderChips([att({ library: "kept", document_id: null })]);
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("letter.pdf")).toBeInTheDocument();
  });

  it.each([
    ["removed", "Removed from Library"],
    ["filing", "Adding to Library…"],
    ["not_filed", "Not added to Library"],
    ["failed", "Not added to Library. Upload it there to keep it."],
  ] as const)("%s shows its label and no link", (library, label) => {
    renderChips([att({ library, document_id: library === "removed" ? 7 : null })]);
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("letter.pdf").closest("li")).toHaveTextContent(label);
  });

  it("a file name is shown as text, never as markup", () => {
    renderChips([att({ filename: "<b>x</b>.pdf", library: "not_filed" })]);
    expect(screen.getByText("<b>x</b>.pdf")).toBeInTheDocument();
  });

  // LUM-1030 W3: a document attached from the Library.
  it("a Library attachment that is kept links to its document", () => {
    renderChips([att({ source: "library", library: "kept", document_id: 5 })]);
    expect(screen.getByRole("link", { name: /letter\.pdf/ })).toHaveAttribute("href", "/documents/5");
  });

  it("a Library attachment that is gone says it is no longer available, with no link", () => {
    renderChips([att({ source: "library", library: "removed", document_id: null })]);
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("letter.pdf").closest("li")).toHaveTextContent("No longer available");
    expect(screen.getByText("letter.pdf").closest("li")).not.toHaveTextContent("Removed from Library");
  });

  it("an upload that was removed still says Removed from Library", () => {
    renderChips([att({ source: "upload", library: "removed", document_id: 7 })]);
    expect(screen.getByText("letter.pdf").closest("li")).toHaveTextContent("Removed from Library");
  });
});
