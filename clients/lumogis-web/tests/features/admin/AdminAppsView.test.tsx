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

describe("AdminAppsView — web search (LUM-56)", () => {
  const WEB = (status: string) => ({ id: "web_search", status, members_set_up: null });

  it("lists Web search after Voice and links to its own page, with Turn on while it is not set up", async () => {
    mount([...PARTS, WEB("not_set_up")]);
    const list = await screen.findByRole("list", { name: "Parts of Lumogis" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows.at(-1)).toHaveAttribute("data-testid", "app-part-web_search");
    expect(rows.at(-1)).toHaveTextContent("Web search");
    expect(rows.at(-1)).toHaveTextContent("Look things up on the web from chat");
    const link = screen.getByRole("link", { name: "Turn on: Web search" });
    expect(link).toHaveAttribute("href", "/settings/web-search");
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("says Manage once it is on, and points a change at the Web search page", async () => {
    mount([...PARTS, WEB("on")]);
    expect(await screen.findByRole("link", { name: "Manage: Web search" })).toBeInTheDocument();
    expect(statusWords({ id: "web_search", status: "changing" })).toBe("Changing… (see Web search)");
    expect(statusWords({ id: "web_search", status: "needs_attention" })).toBe("Needs attention");
  });
});

describe("AdminAppsView — Home Assistant (LUM-908)", () => {
  const HA = (status: string) => ({ id: "home_assistant", status, members_set_up: null });

  it("lists Home Assistant after Web search, with Set up while it is not connected", async () => {
    mount([...PARTS, HA("not_set_up")]);
    const list = await screen.findByRole("list", { name: "Parts of Lumogis" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows.at(-1)).toHaveAttribute("data-testid", "app-part-home_assistant");
    expect(rows.at(-1)).toHaveTextContent("Home Assistant");
    expect(screen.getByRole("link", { name: "Set up: Home Assistant" })).toHaveAttribute("href", "/settings/home-assistant");
  });

  it("says Manage once it is on, and Needs attention when the server says so", async () => {
    mount([...PARTS, HA("on")]);
    expect(await screen.findByRole("link", { name: "Manage: Home Assistant" })).toBeInTheDocument();
    expect(statusWords({ id: "home_assistant", status: "needs_attention" })).toBe("Needs attention");
  });
});

describe("AdminAppsView: text cleaner (LUM-1124, preview)", () => {
  it("has no row unless the server sends one", async () => {
    mount();
    await screen.findByRole("list", { name: "Parts of Lumogis" });
    expect(screen.queryByTestId("app-part-text_cleaner")).toBeNull();
  });

  it("links to its own page and says what it is for", async () => {
    mount([...PARTS, { id: "text_cleaner", status: "not_set_up", members_set_up: null }]);
    expect(await screen.findByTestId("app-part-text_cleaner")).toHaveTextContent("Hides names and numbers in a question before it goes online, at the level Online AI, cleaned.");
    expect(screen.getByRole("link", { name: "Turn on: Text cleaner" })).toHaveAttribute("href", "/settings/text-cleaner");
    expect(statusWords({ id: "text_cleaner", status: "changing" })).toBe("Changing… (see Text cleaner)");
  });
});
