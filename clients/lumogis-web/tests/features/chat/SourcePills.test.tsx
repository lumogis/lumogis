// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { SourcePills } from "../../../src/features/chat/SourcePills";
import { sourceItems, webSourceItems } from "../../../src/features/chat/sourceNames";

function renderPills(items: Parameters<typeof SourcePills>[0]["items"]) {
  return render(
    <MemoryRouter>
      <SourcePills items={items} />
    </MemoryRouter>,
  );
}

describe("SourcePills", () => {
  it("links a document to its Library page", () => {
    renderPills([{ name: "car.pdf", documentId: 7, snippet: null, pages: [] }]);
    expect(screen.getByText("Looked at:")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "car.pdf" })).toHaveAttribute("href", "/documents/7");
  });

  it("shows the snippet in a popover on click, with an Open document link", async () => {
    renderPills([{ name: "car.pdf", documentId: 7, snippet: "Cover ends <b>in May</b>", pages: [] }]);
    expect(screen.queryByTestId("chat-source-snippet")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "car.pdf" }));
    const snippet = await screen.findByTestId("chat-source-snippet");
    expect(snippet).toHaveTextContent("Cover ends <b>in May</b>");
    expect(snippet.querySelector("b")).toBeNull();
    expect(screen.getByRole("link", { name: "Open document" })).toHaveAttribute("href", "/documents/7");
  });

  it("a document that is gone is a plain pill with a note, no link and no snippet", () => {
    renderPills([{ name: "gone.pdf", documentId: null, snippet: null, pages: [] }]);
    expect(screen.getByText("gone.pdf")).toBeInTheDocument();
    expect(screen.getByText("No longer in your Library")).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("a legacy ref (no document_id key) is a plain pill without the note", () => {
    renderPills(sourceItems([{ file_path: "/w/old.pdf" }]));
    expect(screen.getByText("old.pdf")).toBeInTheDocument();
    expect(screen.queryByText("No longer in your Library")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("merges duplicates by document id", () => {
    renderPills([
      { name: "a.pdf", documentId: 1, snippet: null, pages: [] },
      { name: "a.pdf", documentId: 1, snippet: null, pages: [] },
      { name: "a.pdf", documentId: 2, snippet: null, pages: [] },
    ]);
    expect(screen.getAllByRole("link")).toHaveLength(2);
  });

  it("renders nothing without items", () => {
    const { container } = renderPills([]);
    expect(container).toBeEmptyDOMElement();
  });

  // LUM-972: the page the passage starts on, as a muted text node.
  it("shows the page after the name when pages are known", () => {
    renderPills([{ name: "term.docx", documentId: 3, snippet: null, pages: [3] }]);
    expect(screen.getByTestId("chat-source-pages")).toHaveTextContent("· p. 3");
  });

  it("shows no page note without pages", () => {
    renderPills([{ name: "term.docx", documentId: 3, snippet: null, pages: [] }]);
    expect(screen.queryByTestId("chat-source-pages")).toBeNull();
  });

  it("lists where a passage starts: a citation on pages 4-5 shows p. 4", () => {
    const items = sourceItems([{ file_path: "/w/a.pdf", document_id: 1, page_start: 4, page_end: 5 }]);
    renderPills(items);
    expect(screen.getByTestId("chat-source-pages")).toHaveTextContent("· p. 4");
  });

  it("keeps the snippet popover when pages are shown", async () => {
    renderPills([{ name: "a.pdf", documentId: 1, snippet: "Opening text", pages: [2, 5] }]);
    expect(screen.getByTestId("chat-source-pages")).toHaveTextContent("· pp. 2, 5");
    fireEvent.click(screen.getByTestId("chat-source-pill"));
    expect(await screen.findByTestId("chat-source-snippet")).toHaveTextContent("Opening text");
  });

  it("folds the pages of a repeated document into one pill", () => {
    renderPills([
      { name: "a.pdf", documentId: 1, snippet: null, pages: [5] },
      { name: "a.pdf", documentId: 1, snippet: null, pages: [3] },
    ]);
    expect(screen.getAllByTestId("chat-source-pill")).toHaveLength(1);
    expect(screen.getByTestId("chat-source-pages")).toHaveTextContent("· pp. 3, 5");
  });
});

describe("SourcePills — web pages (LUM-56)", () => {
  const web = (url: string, title = "A page") => webSourceItems([{ url, title, host: "example.org" }]);

  it("an https page is a link that opens in a new tab with no opener and no referrer", () => {
    renderPills(web("https://example.org/a"));
    const link = screen.getByRole("link", { name: "A page" });
    expect(link).toHaveAttribute("href", "https://example.org/a");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer nofollow");
  });

  it("a javascript: address is plain text, never a link", () => {
    renderPills(web("javascript:alert(1)", "Click me"));
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("Click me")).toBeInTheDocument();
    expect(document.querySelector('[href^="javascript"]')).toBeNull();
  });

  it("the same address twice is one pill", () => {
    renderPills([...web("https://example.org/a"), ...web("https://example.org/a")]);
    expect(screen.getAllByTestId("chat-source-pill")).toHaveLength(1);
  });

  it("grouped mode puts a Web group after Household", () => {
    render(
      <MemoryRouter>
        <SourcePills
          grouped
          items={[
            ...web("https://example.org/a"),
            { name: "tax.pdf", documentId: 3, snippet: null, pages: [], whose: "household" },
            { name: "car.pdf", documentId: 4, snippet: null, pages: [], whose: "yours" },
          ]}
        />
      </MemoryRouter>,
    );
    const groups = screen.getAllByTestId(/^chat-sources/).map((g) => g.getAttribute("data-testid"));
    expect(groups).toEqual(["chat-sources-yours", "chat-sources-household", "chat-sources-web"]);
    expect(screen.getByTestId("chat-sources-web")).toHaveTextContent("Web");
    expect(screen.getByTestId("chat-sources-web").querySelector("a")).toHaveAttribute("href", "https://example.org/a");
    // The web page is not repeated under "Looked at:".
    expect(screen.queryByTestId("chat-sources")).toBeNull();
  });
});
