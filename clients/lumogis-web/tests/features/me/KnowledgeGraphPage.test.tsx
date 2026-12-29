// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1061: a member can open Settings → Knowledge graph by address while the graph
// is off, so the read-only card must follow the shell flag, never claim "on".

import { afterEach, describe, expect, it } from "vitest";
import { cleanup, screen } from "@testing-library/react";

import { KG_MEMBER_OFF, KG_MEMBER_ON, KnowledgeGraphPage } from "../../../src/features/me/KnowledgeGraphPage";
import { jsonResponse } from "../../helpers/jsonResponse";
import { makeWorld, renderInApp } from "../models/modelsFixtures";

afterEach(() => cleanup());

function shell(on: boolean) {
  return {
    email_connected: false, can_act: false, pending_approvals: 0, voice_available: false,
    online_ai_allowed: false, knowledge_graph_on: on, web_search_available: false, calendar_on: false, feeds_on: false, paperless_on: false,
  };
}

describe("KnowledgeGraphPage (member)", () => {
  it.each([
    [true, KG_MEMBER_ON],
    [false, KG_MEMBER_OFF],
  ])("knowledge_graph_on=%s reads the matching sentence, with no switch", async (on, sentence) => {
    const { fetchImpl, calls } = makeWorld("user", (u) => (u.includes("/api/v1/me/shell") ? jsonResponse(200, shell(on)) : null));
    renderInApp(<KnowledgeGraphPage />, fetchImpl, "/settings/knowledge-graph");
    expect(await screen.findByText(sentence)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Turn (on|off)/ })).toBeNull();
    expect(calls.some((c) => c.url.includes("/api/v1/admin/"))).toBe(false);
    // LUM-960: the household tools are the admin page's; a member's page makes no such call.
    expect(calls.some((c) => c.url.includes("/kg/") || c.url.includes("/review-queue"))).toBe(false);
  });
});
