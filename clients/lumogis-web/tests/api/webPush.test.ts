// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-648 (Fable R3 D6.1) — the notify_on_signals toggle must hit the REAL route
// `PATCH /api/v1/notifications/subscriptions/{id}` (there is NO `/preferences`
// suffix). A mocked wrong URL would pass while the real UI 404s, so assert the
// literal path the helper builds.

import { describe, expect, it, vi } from "vitest";

import type { ApiClient } from "../../src/api/client";
import { deleteOwnWebPushRowForSubscription, patchWebPushSubscription } from "../../src/api/webPush";

describe("patchWebPushSubscription", () => {
  it("PATCHes /api/v1/notifications/subscriptions/{id} (no /preferences suffix)", async () => {
    const patchJson = vi.fn().mockResolvedValue({ id: 7, notify_on_signals: true });
    const client = { patchJson } as unknown as ApiClient;

    await patchWebPushSubscription(client, 7, { notify_on_signals: true });

    expect(patchJson).toHaveBeenCalledTimes(1);
    const [path, body] = patchJson.mock.calls[0]!;
    expect(path).toBe("/api/v1/notifications/subscriptions/7");
    expect(path).not.toContain("/preferences");
    expect(body).toEqual({ notify_on_signals: true });
  });
});

describe("deleteOwnWebPushRowForSubscription (LUM-886, LUM-933)", () => {
  const sub = {
    toJSON: () => ({ endpoint: "https://push.example/a", keys: { p256dh: "p", auth: "a" } }),
  } as unknown as PushSubscription;

  function clientAnswering(res: Response) {
    const fetchOnce = vi.fn().mockResolvedValue(res);
    return { fetchOnce, client: { fetchOnce } as unknown as ApiClient };
  }

  it("sends one DELETE with the endpoint in the body, never in the address, and returns the choices", async () => {
    const { client, fetchOnce } = clientAnswering(
      new Response(JSON.stringify({ id: 7, notify_on_signals: true, notify_on_shared_scope: false }), { status: 200 }),
    );
    expect(await deleteOwnWebPushRowForSubscription(client, sub)).toEqual({
      deleted: { notify_on_signals: true, notify_on_shared_scope: false },
    });
    expect(fetchOnce).toHaveBeenCalledTimes(1);
    const [path, init] = fetchOnce.mock.calls[0]!;
    expect(path).toBe("/api/v1/notifications/subscriptions");
    expect(init.method).toBe("DELETE");
    expect(JSON.parse(init.body as string)).toEqual({ endpoint: "https://push.example/a" });
  });

  it.each([
    [401, "unauthorized"],
    [404, "skipped"],
    [503, "skipped"],
  ])("a %i is %j", async (status, expected) => {
    const { client } = clientAnswering(new Response("{}", { status }));
    expect(await deleteOwnWebPushRowForSubscription(client, sub)).toBe(expected);
  });

  it('is "skipped" without a request when the subscription has no endpoint', async () => {
    const { client, fetchOnce } = clientAnswering(new Response("{}"));
    const empty = { toJSON: () => ({}) } as unknown as PushSubscription;
    expect(await deleteOwnWebPushRowForSubscription(client, empty)).toBe("skipped");
    expect(fetchOnce).not.toHaveBeenCalled();
  });
});
