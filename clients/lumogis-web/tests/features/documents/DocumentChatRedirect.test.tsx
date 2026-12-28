// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1030 W5 — the old document chat address redirects into a new chat with the document
// attached (the page that consumes the state is tested in ChatPage.attachments.test.tsx).

import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { DocumentChatRedirect } from "../../../src/features/documents/DocumentChatRedirect";

function Landing(): JSX.Element {
  const loc = useLocation();
  return (
    <p data-testid="landing" data-state={JSON.stringify(loc.state)}>
      {loc.pathname}
    </p>
  );
}

function renderAt(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/documents/:documentId/chat" element={<DocumentChatRedirect />} />
        <Route path="/chat" element={<Landing />} />
      </Routes>
    </MemoryRouter>,
  );
  return screen.getByTestId("landing");
}

describe("DocumentChatRedirect (LUM-1030 W5)", () => {
  it("opens a new chat with the document attached", () => {
    const landing = renderAt("/documents/5/chat");
    expect(landing).toHaveTextContent("/chat");
    expect(JSON.parse(landing.dataset.state ?? "null")).toEqual({ newChat: true, attachDocumentId: 5 });
  });

  it.each(["abc", "0", "5abc", "2147483648"])("an id that is not a document id (%s) opens a plain new chat", (raw) => {
    const landing = renderAt(`/documents/${raw}/chat`);
    expect(landing).toHaveTextContent("/chat");
    expect(JSON.parse(landing.dataset.state ?? "null")).toEqual({ newChat: true });
  });
});
