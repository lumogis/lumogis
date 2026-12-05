// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ContextUsedStrip } from "../../../src/features/document-chat/ContextUsedStrip";

describe("ContextUsedStrip", () => {
  it("renders citation chunk indices from props", () => {
    render(
      <ContextUsedStrip
        citations={[
          { chunk_index: 4, file_path: "/a.pdf", score: 0.8, score_kind: "rerank" },
          { chunk_index: 7, file_path: "/a.pdf", score: 0.7, score_kind: "rerank" },
          { chunk_index: 12, file_path: "/a.pdf", score: 0.6, score_kind: "rerank" },
        ]}
      />,
    );
    expect(screen.getByTestId("context-used-strip")).toHaveTextContent("Context used: chunks 4, 7, 12");
  });

  it("shows each chunk's page or page range when known (LUM-972)", () => {
    render(
      <ContextUsedStrip
        citations={[
          { chunk_index: 3, file_path: "/a.pdf", score: 0.8, score_kind: "rerank", page_start: 2, page_end: 2 },
          { chunk_index: 7, file_path: "/a.pdf", score: 0.7, score_kind: "rerank", page_start: 4, page_end: 5 },
        ]}
      />,
    );
    expect(screen.getByTestId("context-used-strip")).toHaveTextContent("Context used: chunks 3 (p. 2), 7 (pp. 4\u20135)");
  });

  it("mixes chunks with and without pages", () => {
    render(
      <ContextUsedStrip
        citations={[
          { chunk_index: 3, file_path: "/a.pdf", score: 0.8, score_kind: "rerank", page_start: 2, page_end: 2 },
          { chunk_index: 9, file_path: "/a.pdf", score: 0.7, score_kind: "rerank" },
        ]}
      />,
    );
    expect(screen.getByTestId("context-used-strip")).toHaveTextContent("Context used: chunks 3 (p. 2), 9");
  });

  it("returns null when citations are empty", () => {
    const { container } = render(<ContextUsedStrip citations={[]} />);
    expect(container.firstChild).toBeNull();
  });
});
