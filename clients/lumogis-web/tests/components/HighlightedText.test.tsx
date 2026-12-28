// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { HighlightedText } from "../../src/components/HighlightedText";

describe("HighlightedText (LUM-1049, W1)", () => {
  it("marks a code-point span, not a UTF-16 one", () => {
    const { container } = render(<HighlightedText text="👍 Roofer" spans={[{ start: 2, end: 8 }]} />);
    const marks = container.querySelectorAll("mark");
    expect(marks).toHaveLength(1);
    expect(marks[0]!.textContent).toBe("Roofer");
    expect(container.textContent).toBe("👍 Roofer");
  });

  it("ignores spans out of range or empty, and renders plain text without spans", () => {
    const { container } = render(
      <HighlightedText text="abc" spans={[{ start: 2, end: 9 }, { start: 1, end: 1 }, { start: 2, end: 1 }]} />,
    );
    expect(container.querySelectorAll("mark")).toHaveLength(0);
    expect(container.textContent).toBe("abc");
    const none = render(<HighlightedText text="plain" spans={[]} />);
    expect(none.container.querySelectorAll("mark")).toHaveLength(0);
  });

  it("builds text nodes only: markup in the text stays text", () => {
    const { container } = render(<HighlightedText text="<b>x</b> y" spans={[{ start: 7, end: 8 }]} />);
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toBe("<b>x</b> y");
  });
});
