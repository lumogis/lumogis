// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-196 — the line shown in place of "Show as map" when the knowledge graph is off.

import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  GRAPH_OFF_MAP_HINT,
  GRAPH_OFF_MAP_HINT_ADMIN,
  GraphOffHint,
} from "../../src/components/GraphOffHint";

let shell: { knowledge_graph_on: boolean } | undefined;
let role: "admin" | "user" = "user";

vi.mock("../../src/api/meShell", () => ({ useShellState: () => shell }));
vi.mock("../../src/auth/AuthProvider", () => ({ useUser: () => ({ id: "u1", role }) }));

function mount() {
  return render(
    <MemoryRouter>
      <GraphOffHint />
    </MemoryRouter>,
  );
}

describe("GraphOffHint", () => {
  beforeEach(() => {
    shell = { knowledge_graph_on: false };
    role = "user";
  });

  it("tells a member who can turn the graph on, without a link", () => {
    mount();
    expect(screen.getByTestId("graph-off-hint")).toHaveTextContent(GRAPH_OFF_MAP_HINT);
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("gives an admin a link to Settings instead of 'your household admin'", () => {
    role = "admin";
    mount();
    const hint = screen.getByTestId("graph-off-hint");
    expect(hint).toHaveTextContent(GRAPH_OFF_MAP_HINT_ADMIN);
    expect(hint).not.toHaveTextContent("household admin");
    expect(screen.getByRole("link", { name: "Turn it on in Settings" })).toHaveAttribute(
      "href",
      "/settings/knowledge-graph",
    );
  });

  it("shows nothing when the graph is on", () => {
    shell = { knowledge_graph_on: true };
    mount();
    expect(screen.queryByTestId("graph-off-hint")).toBeNull();
  });

  it("shows nothing while the shell state is unknown", () => {
    shell = undefined;
    mount();
    expect(screen.queryByTestId("graph-off-hint")).toBeNull();
  });
});
