// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Apps (LUM-1061): one row per optional part with honest status words.
// Counts and statuses are computed on the server (test_api_v1_admin_apps.py).

import { afterEach, describe, expect, it } from "vitest";
import { cleanup, screen, within } from "@testing-library/react";

import { AdminAppsView } from "../../../src/features/admin/AdminAppsView";
import { statusWords } from "../../../src/features/admin/appStatusWords";
import { jsonResponse } from "../../helpers/jsonResponse";
import { makeWorld, renderInApp } from "../models/modelsFixtures";

afterEach(() => cleanup());

const PARTS = [
  { id: "email", status: "set_up", members_set_up: 2 },
  { id: "feeds", status: "set_up", members_set_up: 1 },
  { id: "paperless", status: "not_set_up", members_set_up: 0 },
  { id: "knowledge_graph", status: "not_set_up", members_set_up: null },
  { id: "voice", status: "not_installed", members_set_up: null },
];

function mount(parts = PARTS) {
  const { fetchImpl } = makeWorld("admin", (u) => (u.includes("/api/v1/admin/apps") ? jsonResponse(200, { parts }) : null));
  renderInApp(<AdminAppsView />, fetchImpl, "/settings/apps");
}

describe("AdminAppsView", () => {
  it("lists the five parts in order with their status words", async () => {
    mount();
    const list = await screen.findByRole("list", { name: "Parts of Lumogis" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows.map((r) => r.getAttribute("data-testid"))).toEqual([
      "app-part-email",
      "app-part-feeds",
      "app-part-paperless",
      "app-part-knowledge_graph",
      "app-part-voice",
    ]);
    expect(rows[0]).toHaveTextContent("Set up by 2 members");
    expect(rows[1]).toHaveTextContent("Set up by 1 member");
    expect(rows[1]).not.toHaveTextContent("1 members");
    expect(rows[2]).toHaveTextContent("Not set up yet");
    expect(rows[4]).toHaveTextContent("Not installed on this server");
    expect(within(rows[4]).getByText("How to add it")).toBeInTheDocument();
  });

  it("links the knowledge graph to its own page and has no switch of its own", async () => {
    mount();
    const link = await screen.findByRole("link", { name: "Turn on: Knowledge graph" });
    expect(link).toHaveAttribute("href", "/settings/knowledge-graph");
    expect(screen.getByRole("link", { name: "Open: Email" })).toHaveAttribute("href", "/settings/email");
    expect(screen.getByRole("link", { name: "Set up: Paperless" })).toHaveAttribute("href", "/settings/paperless");
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("says Manage for a graph that is on, and words every status", async () => {
    mount([...PARTS.slice(0, 3), { id: "knowledge_graph", status: "on", members_set_up: null }, PARTS[4]]);
    expect(await screen.findByRole("link", { name: "Manage: Knowledge graph" })).toBeInTheDocument();
    expect(statusWords({ id: "knowledge_graph", status: "changing" })).toBe("Changing… (see Knowledge graph)");
    expect(statusWords({ id: "knowledge_graph", status: "needs_attention" })).toBe("Needs attention");
    expect(statusWords({ id: "voice", status: "on" })).toBe("On");
  });
});
