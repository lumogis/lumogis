// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { render, screen, within } from "@testing-library/react";
import { FileText } from "lucide-react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { Row, RowList } from "../../../src/components/page/RowList";

function renderRows(children: JSX.Element) {
  return render(
    <MemoryRouter>
      <RowList data-testid="rows">{children}</RowList>
    </MemoryRouter>,
  );
}

describe("RowList / Row", () => {
  it("renders a list with the test id and one listitem per row", () => {
    renderRows(
      <>
        <Row to="/a" icon={FileText} title="A" />
        <Row icon={FileText} title="B" />
      </>,
    );
    const list = screen.getByTestId("rows");
    expect(list.tagName).toBe("UL");
    expect(list).toHaveAttribute("role", "list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
  });

  it("a row with `to` is one 44 px-safe link with a chevron", () => {
    renderRows(<Row to="/documents/7" icon={FileText} title="Report" description="Only you" />);
    const link = screen.getByRole("link");
    expect(link).toHaveAttribute("href", "/documents/7");
    expect(link).toHaveTextContent("Report");
    expect(link).toHaveTextContent("Only you");
    expect(link.className).toContain("min-h-14");
    expect(link.className).toContain("ring-inset");
    expect(link.className).not.toContain("min-h-11");
    expect(link.querySelectorAll("svg[aria-hidden]")).toHaveLength(2);
  });

  it("a row without `to` has no link and no chevron but keeps its words", () => {
    renderRows(<Row icon={FileText} title="Reading" description="Reading…" />);
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("Reading")).toBeTruthy();
    expect(screen.getByText("Reading…")).toBeTruthy();
    expect(screen.getByRole("listitem").querySelectorAll("svg[aria-hidden]")).toHaveLength(1);
  });

  it("puts dataAttrs on the li", () => {
    renderRows(<Row to="/a" icon={FileText} title="A" dataAttrs={{ "data-document-id": 7 }} />);
    expect(screen.getByRole("listitem")).toHaveAttribute("data-document-id", "7");
  });

  it("truncateTitle puts the ellipsis and the tooltip on the same span", () => {
    renderRows(
      <>
        <Row to="/a" icon={FileText} title="Long one" truncateTitle />
        <Row to="/b" icon={FileText} title="Short one" />
      </>,
    );
    const truncated = screen.getByText("Long one");
    expect(truncated.className).toContain("truncate");
    expect(truncated).toHaveAttribute("title", "Long one");
    const plain = screen.getByText("Short one");
    expect(plain.className).not.toContain("truncate");
    expect(plain).not.toHaveAttribute("title");
  });

  it("a badge sits after the title in a shrink-0 wrapper; with none there is no first-line wrapper", () => {
    renderRows(
      <>
        <Row to="/a" icon={FileText} title="With" badge={<b data-testid="badge">From email</b>} />
        <Row to="/b" icon={FileText} title="Without" />
      </>,
    );
    const badge = screen.getByTestId("badge");
    expect(badge.parentElement?.className).toContain("shrink-0");
    const line = badge.parentElement?.parentElement as HTMLElement;
    expect(line.className).toContain("flex");
    expect(line.firstElementChild?.textContent).toBe("With");
    const without = screen.getByText("Without");
    expect(without.parentElement?.className).not.toContain("items-center");
  });

  it("descriptionTestId lands on the description span", () => {
    renderRows(<Row to="/a" icon={FileText} title="A" description="facts" descriptionTestId="facts" />);
    expect(screen.getByTestId("facts")).toHaveTextContent("facts");
  });

  it("the description truncates, unless wrapDescription lets it wrap", () => {
    renderRows(
      <>
        <Row to="/a" icon={FileText} title="A" description="cut" descriptionTestId="cut" />
        <Row to="/b" icon={FileText} title="B" description="wrapped" descriptionTestId="wrapped" wrapDescription />
      </>,
    );
    expect(screen.getByTestId("cut").className).toContain("truncate");
    expect(screen.getByTestId("wrapped").className).not.toContain("truncate");
  });

  it("ariaLabel names the link; without it the name is the row text", () => {
    renderRows(
      <>
        <Row to="/a" icon={FileText} title="Alpha" description="one" ariaLabel="Custom name" />
        <Row to="/b" icon={FileText} title="Beta" description="two" />
      </>,
    );
    expect(screen.getByRole("link", { name: "Custom name" })).toBeTruthy();
    // No CSS here, so the two spans are inline and join up; on the page they are flex items.
    expect(screen.getByRole("link", { name: /^Beta\s*two$/ })).toBeTruthy();
  });
});
