// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * Phase 4D — pure payload + click URL sanitization (bundled into `dist/sw.js` via `swPush.ts`).
 */
import {describe, expect, it} from "vitest";

import {
  normalizePushPayloadFromJson,
  NOTIFICATION_ALLOWED_PATHS,
  PUSH_FALLBACK_BODY,
  PUSH_FALLBACK_TAG,
  PUSH_FALLBACK_TITLE,
  sanitizeNotificationClickUrl,
} from "../../src/pwa/swPush";

describe("sanitizeNotificationClickUrl", () => {
  it("allows only exact allowlisted relative paths without query/hash", () => {
    for (const p of NOTIFICATION_ALLOWED_PATHS) {
      expect(sanitizeNotificationClickUrl(p)).toBe(p);
    }
    expect(sanitizeNotificationClickUrl("/chat/")).toBe("/chat");
    expect(sanitizeNotificationClickUrl("/approvals")).toBe("/approvals");
    // LUM-1143: a reminder that rang opens the page, without a query.
    expect(sanitizeNotificationClickUrl("/reminders?id=1")).toBe("/reminders");
  });

  it("falls back to / for external, scheme, protocol-relative, or non-root-relative values", () => {
    expect(sanitizeNotificationClickUrl("https://evil.test/x")).toBe("/");
    expect(sanitizeNotificationClickUrl("//evil.test/x")).toBe("/");
    expect(sanitizeNotificationClickUrl("javascript:alert(1)")).toBe("/");
    expect(sanitizeNotificationClickUrl("data:text/html,")).toBe("/");
    expect(sanitizeNotificationClickUrl("relative-no-slash")).toBe("/");
  });

  it("strips query and hash; path stays allowlisted", () => {
    expect(sanitizeNotificationClickUrl("/approvals?utm=h")).toBe("/approvals");
    expect(sanitizeNotificationClickUrl("/chat#frag")).toBe("/chat");
  });

  it("rejects disallowed paths", () => {
    expect(sanitizeNotificationClickUrl("/settings")).toBe("/");
    expect(sanitizeNotificationClickUrl("/me")).toBe("/");
  });

  it("allows a speaker request page by its id, and nothing near it", () => {
    const page = "/speaker/3f2b8c1e-9a4d-4e7b-8f10-2c6d5a9b1e04";
    expect(sanitizeNotificationClickUrl(page)).toBe(page);
    expect(sanitizeNotificationClickUrl(`${page}?x=1#y`)).toBe(page);
    expect(sanitizeNotificationClickUrl("/speaker/x")).toBe("/");
    expect(sanitizeNotificationClickUrl(`${page}/more`)).toBe("/");
    expect(sanitizeNotificationClickUrl("/speaker/")).toBe("/");
  });

  it("handles nullish", () => {
    expect(sanitizeNotificationClickUrl(undefined)).toBe("/");
    expect(sanitizeNotificationClickUrl(null)).toBe("/");
  });
});

describe("normalizePushPayloadFromJson", () => {
  it("preserves backend-shaped payload", () => {
    const o = normalizePushPayloadFromJson({
      title: "Lumogis",
      body: "Approval required",
      url: "/approvals",
    });
    expect(o.title).toBe("Lumogis");
    expect(o.body).toBe("Approval required");
    expect(o.tag).toBe(PUSH_FALLBACK_TAG);
    expect(o.targetPath).toBe("/approvals");
  });

  it("uses defaults for missing or malformed input", () => {
    const d = normalizePushPayloadFromJson(undefined);
    expect(d.title).toBe(PUSH_FALLBACK_TITLE);
    expect(d.body).toBe(PUSH_FALLBACK_BODY);
    expect(d.tag).toBe(PUSH_FALLBACK_TAG);
    expect(d.targetPath).toBe("/");

    expect(normalizePushPayloadFromJson(null).targetPath).toBe("/");
    expect(normalizePushPayloadFromJson("nope").title).toBe(PUSH_FALLBACK_TITLE);
    expect(normalizePushPayloadFromJson([]).targetPath).toBe("/");

    expect(
      normalizePushPayloadFromJson({
        malformed: {},
        extra: [1, 2, 3],
      }).tag,
    ).toBe(PUSH_FALLBACK_TAG);
  });

  it("ignores unknown fields", () => {
    const o = normalizePushPayloadFromJson({
      title: "Hi",
      body: "There",
      url: "/chat",
      secret: "x",
      nested: {a: 1},
    } as Record<string, unknown>);
    expect(o.title).toBe("Hi");
    expect(o.body).toBe("There");
    expect(o.targetPath).toBe("/chat");
    expect(JSON.stringify(o)).not.toContain("secret");
  });

  it("caps title and body length", () => {
    const long = "x".repeat(500);
    const o = normalizePushPayloadFromJson({title: long, body: long, url: "/"});
    expect(o.title.length).toBeLessThanOrEqual(120);
    expect(o.body.length).toBeLessThanOrEqual(240);
  });

  it("sanitizes url through same policy as clicks", () => {
    expect(normalizePushPayloadFromJson({title: "a", body: "b", url: "https://x.test/"}).targetPath).toBe("/");
    expect(normalizePushPayloadFromJson({title: "a", body: "b", url: "/approvals"}).targetPath).toBe("/approvals");
  });

  it("gives a speaker request its own tag, so a later push leaves it on the phone", () => {
    const id = "3f2b8c1e-9a4d-4e7b-8f10-2c6d5a9b1e04";
    expect(normalizePushPayloadFromJson({ url: `/speaker/${id}` }).tag).toBe(`speaker-${id}`);
    expect(normalizePushPayloadFromJson({ url: `/speaker/${id}`, tag: "own" }).tag).toBe("own");
    expect(normalizePushPayloadFromJson({ url: "/settings/speakers" }).tag).toBe(PUSH_FALLBACK_TAG);
  });

  it("supports optional tag string", () => {
    expect(normalizePushPayloadFromJson({title: "T", body: "B", url: "/", tag: "lumogis-approval"}).tag).toBe(
      "lumogis-approval",
    );
    expect(normalizePushPayloadFromJson({title: "T", body: "B", url: "/", tag: "x".repeat(200)}).tag.length).toBeLessThanOrEqual(
      64,
    );
  });
});

describe("LUM-648 needs-you / morning-brief push — serializer↔SW wire contract", () => {
  it("routes the exact backend-serialized payload {title,body,url:'/email'} to /email", () => {
    // This is the EXACT JSON services/webpush.build_safe_push_json_from_dict emits
    // for SIGNAL_NEEDS_YOU / SIGNAL_MORNING_BRIEF (no tag, no targetPath key).
    const backendJson = {title: "Landlord needs you", body: "Rent due", url: "/email"};
    const o = normalizePushPayloadFromJson(backendJson);
    expect(o.title).toBe("Landlord needs you");
    expect(o.body).toBe("Rent due");
    expect(o.targetPath).toBe("/email");
  });

  it("clicking the morning message resolves to /today", () => {
    expect(sanitizeNotificationClickUrl("/today")).toBe("/today");
  });

  it("clicking a needs-you push resolves to /email", () => {
    expect(sanitizeNotificationClickUrl("/email")).toBe("/email");
    expect(NOTIFICATION_ALLOWED_PATHS).toContain("/email");
  });

  it("LUM-1038: the what-went-online push keeps week and tz, and nothing else", () => {
    expect(sanitizeNotificationClickUrl("/settings/online")).toBe("/settings/online");
    expect(sanitizeNotificationClickUrl("/settings/online?week=1")).toBe("/settings/online?week=1");
    expect(sanitizeNotificationClickUrl("/settings/online?week=1&tz=UTC")).toBe(
      "/settings/online?week=1&tz=UTC",
    );
    expect(sanitizeNotificationClickUrl("/settings/online?week=1&tz=Europe/Berlin#x")).toBe(
      "/settings/online?week=1&tz=Europe%2FBerlin",
    );
    // Anything else in the query, or a value of the wrong shape, is dropped.
    expect(sanitizeNotificationClickUrl("/settings/online?week=2&x=1&view=household")).toBe(
      "/settings/online",
    );
    expect(sanitizeNotificationClickUrl("/settings/online?tz=../../etc")).toBe("/settings/online");
    expect(sanitizeNotificationClickUrl("/settings/online?tz=" + "A".repeat(65))).toBe("/settings/online");
    // Other paths still lose their query.
    expect(sanitizeNotificationClickUrl("/settings/notifications?week=1")).toBe("/settings/notifications");
  });

  it("a non-allowlisted deep link is still rejected", () => {
    expect(sanitizeNotificationClickUrl("/email/secret")).toBe("/");
    expect(sanitizeNotificationClickUrl("/inbox")).toBe("/");
  });
});
