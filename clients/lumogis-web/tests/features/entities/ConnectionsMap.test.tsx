// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-196 — the entry's connections as an SVG map. Which entries connect is computed by
// the server and proven in test_entity_connections_live.py; here: layout, labels, links.

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { EntityConnection, EntityKind } from "../../../src/api/search";
import {
  CENTRE_RADIUS,
  ConnectionsMap,
  MAP_MAX,
  POINT_RADIUS,
  RING_RADIUS,
  VIEW_HEIGHT,
  VIEW_WIDTH,
  centreLabelBox,
  labelBox,
  radialLayout,
  truncateLabel,
  type LabelBox,
} from "../../../src/features/entities/ConnectionsMap";

const SIZE = { width: VIEW_WIDTH, height: VIEW_HEIGHT };
const LONG = "A".repeat(30);

function conn(i: number, over: Partial<EntityConnection> = {}): EntityConnection {
  return {
    entity_id: `e${i}`,
    name: `Entry ${i}`,
    type: "PERSON",
    kind: "person",
    shared: { document: 1, chat: 0, note: 0 },
    total_shared: 1,
    last_shared_at: "2026-12-03T10:00:00Z",
    examples: [],
    ...over,
  };
}

const many = (n: number, over: (i: number) => Partial<EntityConnection> = () => ({})) =>
  Array.from({ length: n }, (_, i) => conn(i, over(i)));

function intersects(a: LabelBox, b: LabelBox): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

describe("radialLayout (M1)", () => {
  it.each([1, 2, 12])("puts %i points on one ring around the centre", (n) => {
    const pts = radialLayout(many(n), SIZE);
    expect(pts).toHaveLength(n);
    for (const p of pts) {
      expect(Math.hypot(p.x - 400, p.y - 300)).toBeCloseTo(RING_RADIUS, 0);
    }
    expect(pts[0]).toMatchObject({ x: 400, y: 90, anchor: "middle" });
  });

  it("n=2: the bottom point is centred too; n=12: right half starts, left half ends", () => {
    const two = radialLayout(many(2), SIZE);
    expect(two[1]).toMatchObject({ x: 400, y: 510, anchor: "middle" });
    const twelve = radialLayout(many(12), SIZE);
    for (const p of twelve) {
      if (p.x > 401) expect(p.anchor).toBe("start");
      else if (p.x < 399) expect(p.anchor).toBe("end");
      else expect(p.anchor).toBe("middle");
    }
  });

  it("groups points by kind, keeping the server order inside a kind", () => {
    const kinds: EntityKind[] = ["other", "person", "org", "person"];
    const pts = radialLayout(many(4, (i) => ({ kind: kinds[i]! })), SIZE);
    expect(pts.map((p) => p.id)).toEqual(["e1", "e3", "e2", "e0"]);
  });
});

describe("label geometry (M2)", () => {
  it.each(Array.from({ length: 12 }, (_, i) => i + 1))(
    "n=%i: no label meets another label, a point or the centre label, and all stay in view",
    (n) => {
      const label = truncateLabel(LONG);
      expect(label.endsWith("…")).toBe(true);
      const pts = radialLayout(many(n), SIZE);
      const boxes = pts.map((p) => labelBox(p, label));
      const centre = centreLabelBox(LONG);
      boxes.forEach((b, i) => {
        expect(b.x).toBeGreaterThanOrEqual(0);
        expect(b.y).toBeGreaterThanOrEqual(0);
        expect(b.x + b.w).toBeLessThanOrEqual(VIEW_WIDTH);
        expect(b.y + b.h).toBeLessThanOrEqual(VIEW_HEIGHT);
        expect(intersects(b, centre)).toBe(false);
        for (let j = i + 1; j < boxes.length; j++) expect(intersects(b, boxes[j]!)).toBe(false);
        for (const p of pts) {
          const dot = { x: p.x - POINT_RADIUS, y: p.y - POINT_RADIUS, w: 2 * POINT_RADIUS, h: 2 * POINT_RADIUS };
          expect(intersects(b, dot)).toBe(false);
        }
        const hub = {
          x: 400 - CENTRE_RADIUS,
          y: 300 - CENTRE_RADIUS,
          w: 2 * CENTRE_RADIUS,
          h: 2 * CENTRE_RADIUS,
        };
        expect(intersects(b, hub)).toBe(false);
      });
    },
  );
});

function mount(entryName: string, connections: EntityConnection[]) {
  function Where() {
    return <span data-testid="where">{useLocation().pathname}</span>;
  }
  return render(
    <MemoryRouter initialEntries={["/entities/head"]}>
      <ConnectionsMap entryName={entryName} connections={connections} />
      <Where />
    </MemoryRouter>,
  );
}

describe("ConnectionsMap", () => {
  it("M2b draws the 12 strongest of 25 and says so; 12 draw without the line", () => {
    const { unmount } = mount("Head", many(25, (i) => ({ total_shared: i === 20 ? 9 : 1 })));
    expect(screen.getAllByRole("link")).toHaveLength(MAP_MAX);
    expect(screen.getByRole("link", { name: /^Entry 20:/ })).toBeInTheDocument();
    expect(
      screen.getByText("The map shows the 12 strongest connections; all 25 are listed below.", {
        selector: "p",
      }),
    ).toBeInTheDocument();
    unmount();
    mount("Head", many(12));
    expect(screen.getAllByRole("link")).toHaveLength(12);
    expect(screen.queryByText(/strongest connections/, { selector: "p" })).toBeNull();
  });

  it("M3 renders a link per connection with the why line, and truncates long names", () => {
    mount("Head", [conn(1, { name: LONG, shared: { document: 2, chat: 1, note: 0 }, total_shared: 3 })]);
    const link = screen.getByRole("link");
    expect(link).toHaveAttribute("href", "/entities/e1");
    expect(link.getAttribute("aria-label")).toContain(LONG);
    expect(link.getAttribute("aria-label")).toContain("Together in 2 documents and 1 chat");
    expect(link.querySelector("text")?.textContent?.endsWith("…")).toBe(true);
    expect(link.querySelector("title")?.textContent).toBe(LONG);
  });

  it("M4 a click opens the entry in the app; a ctrl-click does not navigate in-app", async () => {
    const user = userEvent.setup();
    mount("Head", [conn(1)]);
    expect(screen.getByTestId("where")).toHaveTextContent("/entities/head");
    const link = screen.getByRole("link");
    await user.keyboard("{Control>}");
    await user.click(link);
    await user.keyboard("{/Control}");
    expect(screen.getByTestId("where")).toHaveTextContent("/entities/head");
    await user.click(link);
    expect(screen.getByTestId("where")).toHaveTextContent("/entities/e1");
  });

  it("M5 the legend lists only the kinds present", () => {
    mount("Head", [conn(1, { kind: "person" }), conn(2, { kind: "org" })]);
    const legend = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(legend).toEqual(["People", "Organisations"]);
  });

  it("M6 shows no 'node', 'entity' or 'entities' wording", () => {
    mount("Head", many(3));
    const figure = screen.getByRole("group");
    expect(figure.textContent ?? "").not.toMatch(/\b(node|entity|entities)\b/i);
    expect(figure.getAttribute("aria-label")).not.toMatch(/\b(node|entity|entities)\b/i);
    expect(figure).toHaveAttribute(
      "aria-label",
      "Map of Head and 3 connections. The same entries are listed below.",
    );
  });
});
