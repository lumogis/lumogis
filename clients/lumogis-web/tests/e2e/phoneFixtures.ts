// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Route mocks with LONG names for the 390 px sweep (LUM-1016). An empty list cannot
// overflow, so the data routes are served from here: every name is at least 80
// characters and carries one 60-character unbroken token, which is what makes wrapping
// actually get tested. The response shapes are copied from the mocks in
// entity-browser.spec.ts, documents.spec.ts, search.spec.ts and the generated OpenAPI
// types. Mocking is fine here: the spec asserts client layout, not server logic.

import type { Page, Route } from "@playwright/test";

import { PHONE_DOCUMENT_ID, PHONE_ENTRY_ID } from "./phonePages";

export const LONG_TOKEN = "unbrokenlongtoken".repeat(4).slice(0, 60);
/** 80+ characters with a 60-character unbroken token inside. */
export const LONG_NAME = `Household insurance renewal and boiler service paperwork ${LONG_TOKEN} final`;

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

function entityCard(id: string, name: string): Record<string, unknown> {
  return {
    entity_id: id,
    name,
    type: "PROJECT",
    aliases: [`${LONG_NAME} (alias)`],
    summary: `${LONG_NAME}. ${LONG_NAME}.`,
    sources: [],
    scope: "personal",
    owner_user_id: null,
    share_status: "personal",
    is_owner: true,
    version: 1,
  };
}

function documentSummary(id: number): Record<string, unknown> {
  return {
    document_id: id,
    display_name: `${LONG_NAME}.pdf`,
    file_path: `/library/${LONG_NAME}.pdf`,
    file_type: "pdf",
    chunk_count: 3,
    entity_count: 1,
    scope: "personal",
    status: "indexed",
    indexed_at: "2026-11-01T12:00:00+00:00",
    error_message: null,
    share_status: "personal",
    in_flight_share_job_id: null,
    is_owner: true,
  };
}

/** Serve the data routes with long names. Call before `page.goto`. */
export async function mockPhoneData(page: Page): Promise<void> {
  // Entries (What Lumogis knows, the entry page, search hits).
  await page.route("**/api/v1/kg/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/v1/kg/search") return json(route, 200, { entities: [entityCard(PHONE_ENTRY_ID, LONG_NAME)] });
    if (path === "/api/v1/kg/entities") {
      return json(route, 200, {
        entities: [
          {
            entity_id: PHONE_ENTRY_ID,
            name: LONG_NAME,
            type: "PROJECT",
            kind: "project",
            aliases: [`${LONG_NAME} (alias)`],
            alias_count: 1,
            scope: "personal",
            share_status: "personal",
            is_owner: true,
            mention_count: 2,
            last_mentioned_at: "2026-11-03T10:00:00Z",
          },
        ],
        counts: { person: 0, org: 0, project: 1, concept: 0, other: 0 },
        total: 1,
      });
    }
    if (path.endsWith("/mentions")) {
      return json(route, 200, {
        mentions: [{ kind: "document", ref_id: String(PHONE_DOCUMENT_ID), title: `${LONG_NAME}.pdf`, mentioned_at: "2026-11-03T10:00:00Z" }],
        counts: { document: 1, chat: 0, ai_tool: 0 },
        total: 1,
      });
    }
    if (path.endsWith("/connections")) {
      return json(route, 200, { connections: [], total: 0, truncated: false });
    }
    if (path.endsWith("/history")) return json(route, 200, { items: [] });
    if (path === `/api/v1/kg/entities/${PHONE_ENTRY_ID}`) return json(route, 200, entityCard(PHONE_ENTRY_ID, LONG_NAME));
    return route.continue();
  });
  await page.route("**/api/v1/documents/search**", (route) =>
    json(route, 200, {
      hits: [
        {
          document_id: PHONE_DOCUMENT_ID,
          display_name: `${LONG_NAME}.pdf`,
          file_path: `/library/${LONG_NAME}.pdf`,
          file_type: "pdf",
          scope: "personal",
          is_owner: true,
          indexed_at: "2026-11-01T12:00:00+00:00",
          matched_in: ["name", "content"],
          name_highlights: [{ start: 0, end: 4 }],
          // A long unbroken token in a line-clamp box, so the sweeps measure the worst case.
          excerpt: `${LONG_NAME} ${LONG_NAME}`,
          highlights: [{ start: 0, end: 4 }],
          projects: [{ project_id: "p-phone", name: LONG_NAME }],
        },
      ],
      degraded: false,
      reason: null,
    }),
  );

  // Documents (the Library and one document page).
  await page.route(/\/api\/v1\/documents(\?.*)?$/, async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    return json(route, 200, { documents: [documentSummary(PHONE_DOCUMENT_ID), documentSummary(PHONE_DOCUMENT_ID + 1)] });
  });
  await page.route(`**/api/v1/documents/${PHONE_DOCUMENT_ID}`, async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    return json(route, 200, {
      ...documentSummary(PHONE_DOCUMENT_ID),
      file_hash: "deadbeef",
      entities: [{ entity_id: PHONE_ENTRY_ID, name: LONG_NAME, entity_type: "PROJECT" }],
      source_available: true,
    });
  });

  // Approvals: two denied actions with long connector names.
  await page.route("**/api/v1/approvals/pending**", (route) =>
    json(route, 200, {
      pending: [0, 1].map((i) => ({
        kind: "denied_action",
        action_log_id: 9100 + i,
        connector: `${LONG_NAME}-${i}`,
        action_type: `send_${LONG_TOKEN}`,
        risk_tier: "medium",
        input_summary: `${LONG_NAME} ${LONG_NAME}`,
        occurred_at: "2026-11-24T09:00:00Z",
        elevation_eligible: true,
        suggested_action: "set_connector_do",
      })),
    }),
  );

  // Today: what is new this week, with long names in the highlight and in a row. Registered
  // after the "**/api/v1/kg/**" route above, so it is asked first.
  await page.route("**/api/v1/kg/new", (route) => {
    const found = (id: string, kind: string, items = 1) => ({
      id,
      name: LONG_NAME,
      kind,
      items,
      source_kind: "document",
      source_title: `${LONG_NAME}.pdf`,
      found_at: "2026-11-23T10:00:00Z",
    });
    return json(route, 200, {
      total: 7,
      counts: { person: 6, org: 0, project: 1, concept: 0, other: 0 },
      entries: [found(PHONE_ENTRY_ID, "project", 3), ...[1, 2, 3, 4, 5, 6].map((n) => found(`new-${n}`, "person"))],
      appears_with: [{ id: "new-1", name: LONG_NAME }],
    });
  });

  // Today: one long name in each of its four other parts.
  await page.route("**/api/v1/me/today", (route) =>
    json(route, 200, {
      date: "2026-11-24",
      reminders: [
        {
          id: "00000000-0000-4000-8000-000000000001",
          text: LONG_NAME,
          date: "2026-11-24",
          time: "09:00",
          repeat: "none",
          every: 1,
          weekdays: [],
          timezone: "Europe/Berlin",
          state: "due",
          when: "Today 09:00",
          rings_at: null,
          due_at: "2026-11-24T08:00:00Z",
          snoozed_until: null,
        },
      ],
      email: { count: 1, items: [{ id: "mail-phone-1", title: LONG_NAME, sender: LONG_NAME, when: "Monday" }] },
    }),
  );
  await page.route("**/api/v1/me/today/appointments", (route) =>
    json(route, 200, {
      connected: true,
      incomplete: false,
      items: [{ time: "10:40", title: LONG_NAME, location: LONG_NAME, all_day: false }],
    }),
  );
  await page.route("**/api/v1/me/today/house", (route) =>
    json(route, 200, {
      connected: true,
      incomplete: false,
      items: [{ kind: "open", name: LONG_NAME, words: "open", room: LONG_NAME, since: "yesterday 21:10" }],
    }),
  );

  // Notes: no older notes waiting for the one-time offer (LUM-977).
  await page.route(/\/api\/v1\/captures\/older-notes$/, (route) => json(route, 200, { count: 0 }));

  // Notes page: one note with a long name.
  await page.route(/\/api\/v1\/captures(\?.*)?$/, async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    return json(route, 200, {
      captures: [
        {
          id: "cap-phone-1",
          attachment_count: 0,
          capture_type: "text",
          created_at: "2026-11-24T09:00:00Z",
          status: "indexed",
          in_chat: true,
          pinned: false,
          recall_state: "current",
          title: LONG_NAME,
          text: `${LONG_NAME} ${LONG_NAME}`,
          transcript_count: 0,
          updated_at: "2026-11-24T09:00:00Z",
        },
      ],
      limit: 50,
      offset: 0,
      total: 1,
    });
  });
}
