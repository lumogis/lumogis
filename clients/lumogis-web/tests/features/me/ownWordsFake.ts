// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1145 — a fake API for the own-words and suggestion tests.
import { vi } from "vitest";

import { jsonResponse } from "../../helpers/jsonResponse";

const cat = (slug: string, label: string, parent = "", extra: Record<string, unknown> = {}) => ({
  slug, label, parent, enabled: true, is_custom: false, is_protected: false, sort: 0, hint: "", ...extra,
});

export const ITEMS = [
  cat("family_personal", "People"),
  cat("admin", "Admin"),
  cat("school", "School", "admin", { hint: "from a school" }),
];

export const place = (label: string, extra: Record<string, unknown> = {}) => ({
  slug: null, on: true, label, parent: "admin", senders: [], values: [], words: [], about: "", ...extra,
});

export const mail = (id: string, title: string) => ({
  signal_id: id, from_addr: "office@school.example", title, date: "2026-12-01T09:00:00Z", files: true,
});

export interface FakeOpts {
  /** The answer to reading one sentence: a body, or an error status and code. */
  read?: (text: string) => { places?: unknown[]; note?: string | null; fail?: [number, string] };
  older?: unknown[];
  suggestions?: unknown[];
  save?: [number, string];
  turnDown?: [number, string];
}

export function ownWordsApi(opts: FakeOpts = {}) {
  const posts: { path: string; body: Record<string, unknown> }[] = [];
  let suggestions = opts.suggestions ?? [];
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const u = String(input);
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
    if (u.includes("/auth/me")) return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
    if (init?.method === "POST") posts.push({ path: u.replace(/^.*\/api\/v1\//, ""), body });
    if (u.endsWith("/own-words/read")) {
      const res = opts.read?.(String(body.text)) ?? {};
      if (res.fail) return jsonResponse(res.fail[0], { detail: { code: res.fail[1] } });
      return jsonResponse(200, { places: res.places ?? [], note: res.note ?? null });
    }
    if (u.endsWith("/own-words/save")) {
      if (opts.save) return jsonResponse(opts.save[0], { detail: { code: opts.save[1] } });
      // As the server: a suggestion goes once a label has its name or a rule its company.
      const names = (body.categories as { label?: string }[]).map((c) => c.label?.toLowerCase());
      const ruled = (body.rules as { match: { sender_domain?: string[] } }[]).flatMap((r) =>
        (r.match.sender_domain ?? []).map((d) => `from:${d}`),
      );
      suggestions = (suggestions as { key: string; label: string }[]).filter(
        (s) => !names.includes(s.label.toLowerCase()) && !ruled.includes(s.key),
      );
      const rules = (body.rules as { match: unknown; slug: string }[]).map((r, i) => ({
        rule_id: `own_${i}`, match: r.match, category: r.slug,
      }));
      return jsonResponse(200, { rules });
    }
    if (u.endsWith("/own-words/older")) {
      const mails = opts.older ?? [];
      return jsonResponse(200, { folder: "Admin", mails, more: false, checked: true });
    }
    if (u.endsWith("/own-words/count")) return jsonResponse(200, { total: 7 });
    if (u.endsWith("/turn-down")) {
      if (opts.turnDown) return jsonResponse(opts.turnDown[0], { detail: { code: opts.turnDown[1] } });
      suggestions = (suggestions as { key: string }[]).filter((s) => s.key !== body.key);
      return new Response(null, { status: 204 });
    }
    if (u.endsWith("/label-suggestions")) return jsonResponse(200, { suggestions });
    if (u.endsWith("/email/moves")) return jsonResponse(200, { steps: [7], moved: 2, skipped: [] });
    if (u.endsWith("/undo")) return jsonResponse(202, { undone: 2, kept: 0, rules: [] });
    if (u.includes("/email-classification-rules")) return jsonResponse(200, { rules: [] });
    if (u.includes("/email-taxonomy")) return jsonResponse(200, { categories: ITEMS });
    if (u.includes("/me/shell")) return jsonResponse(200, { voice_available: false });
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
  const sent = (path: string) => posts.filter((p) => p.path.endsWith(path)).map((p) => p.body);
  return { fetchImpl, posts, sent };
}
