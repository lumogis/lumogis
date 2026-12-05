// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RichText } from "../../src/components/RichText";

describe("RichText", () => {
  it("a plain string is one text node", () => {
    const { container } = render(<p><RichText text="hello" /></p>);
    expect(container.querySelector("p")?.childNodes).toHaveLength(1);
    expect(container.textContent).toBe("hello");
  });

  it("segments render in order, with bold as <strong>", () => {
    const { container } = render(<p><RichText text={["a ", { b: "B" }, "."]} /></p>);
    expect(container.querySelector("p")?.innerHTML).toBe("a <strong>B</strong>.");
  });

  it("markup in a segment is text, never HTML", () => {
    const { container } = render(<p><RichText text={["x", { b: "<img src=x onerror=alert(1)>" }]} /></p>);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
  });
});
