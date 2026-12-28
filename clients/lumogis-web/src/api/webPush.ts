// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Authenticated REST calls for Web Push (Phase 4C). Mirrors OpenAPI façade; no secrets logged.

import { statusSentence } from "@/copy/errors";

import { ApiClient } from "./client";

export interface VapidPublicKeyResponse {
  public_key: string;
}

export interface WebPushKeys {
  p256dh: string;
  auth: string;
}

/** Outgoing POST /subscribe shape (omit prefs to use server defaults / COALESCE on resubscribe). */
export interface WebPushSubscribePayload {
  endpoint: string;
  keys: WebPushKeys;
  user_agent?: string | null;
  notify_on_signals?: boolean;
  notify_on_shared_scope?: boolean;
}

export interface WebPushSubscriptionCreated {
  id: number;
  already_existed: boolean;
}

export interface WebPushSubscriptionRedacted {
  id: number;
  endpoint_origin: string;
  created_at: string;
  last_seen_at: string;
  last_error: string | null;
  user_agent: string | null;
  notify_on_signals: boolean;
  notify_on_shared_scope: boolean;
}

export interface WebPushSubscriptionsListResponse {
  subscriptions: WebPushSubscriptionRedacted[];
}

export interface WebPushSubscriptionPrefsPatch {
  notify_on_signals?: boolean;
  notify_on_shared_scope?: boolean;
}

export function getVapidPublicKey(client: ApiClient): Promise<VapidPublicKeyResponse> {
  return client.getJson<VapidPublicKeyResponse>("/api/v1/notifications/vapid-public-key");
}

export function listWebPushSubscriptions(
  client: ApiClient,
): Promise<WebPushSubscriptionsListResponse> {
  return client.getJson<WebPushSubscriptionsListResponse>("/api/v1/notifications/subscriptions");
}

export function subscribeWebPush(client: ApiClient, body: WebPushSubscribePayload): Promise<WebPushSubscriptionCreated> {
  return client.postJson<WebPushSubscribePayload, WebPushSubscriptionCreated>(
    "/api/v1/notifications/subscribe",
    body,
  );
}

/**
 * `subscribeWebPush` for the background restore (LUM-933): `fetchOnce`, so it can be aborted and
 * never refreshes or signs anyone out. True when the server stored the row.
 */
export async function subscribeWebPushOnce(
  client: ApiClient,
  body: WebPushSubscribePayload,
  signal: AbortSignal,
): Promise<boolean> {
  const res = await client.fetchOnce("/api/v1/notifications/subscribe", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  return res.ok;
}

/** What a member chose for one browser; put back when they sign in here again. */
export type WebPushChoices = Pick<WebPushSubscriptionRedacted, "notify_on_signals" | "notify_on_shared_scope">;

/** `endpoint` and keys of a browser subscription, or `null` when the browser gives no keys. */
export function webPushMaterial(sub: PushSubscription): Pick<WebPushSubscribePayload, "endpoint" | "keys"> | null {
  const json = sub.toJSON();
  const p256dh = json.keys?.p256dh;
  const auth = json.keys?.auth;
  return json.endpoint && p256dh && auth ? { endpoint: json.endpoint, keys: { p256dh, auth } } : null;
}

/**
 * Delete this member's server row for a browser subscription (sign-out, LUM-886, LUM-933).
 *
 * One `DELETE …/subscriptions` with the endpoint in the body; the answer is the removed row.
 * Uses `fetchOnce` deliberately: no refresh and no `onAuthExpired` while logout is running. A
 * 401 is reported as `"unauthorized"` so the caller can refresh once and retry. `"skipped"`: no
 * row was there, or the server did not confirm the delete.
 */
export async function deleteOwnWebPushRowForSubscription(
  client: ApiClient,
  sub: PushSubscription,
  signal?: AbortSignal,
): Promise<{ deleted: WebPushChoices } | "skipped" | "unauthorized"> {
  const endpoint = sub.toJSON().endpoint;
  if (!endpoint) return "skipped";
  const res = await client.fetchOnce("/api/v1/notifications/subscriptions", {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ endpoint }),
    signal,
  });
  if (res.status === 401) return "unauthorized";
  if (!res.ok) return "skipped";
  const row = (await res.json()) as Partial<WebPushSubscriptionRedacted>;
  return {
    deleted: {
      notify_on_signals: row.notify_on_signals === true,
      notify_on_shared_scope: row.notify_on_shared_scope === true,
    },
  };
}

export function patchWebPushSubscription(
  client: ApiClient,
  subscriptionId: number,
  body: WebPushSubscriptionPrefsPatch,
): Promise<WebPushSubscriptionRedacted> {
  return client.patchJson<WebPushSubscriptionPrefsPatch, WebPushSubscriptionRedacted>(
    `/api/v1/notifications/subscriptions/${subscriptionId}`,
    body,
  );
}

export function deleteWebPushSubscription(client: ApiClient, subscriptionId: number): Promise<void> {
  return client.delete<void>(`/api/v1/notifications/subscriptions/${subscriptionId}`);
}

/**
 * Page copy for the two web-push-specific failures; `null` means "no specific copy": the
 * caller falls through to `describeError` (LUM-1016). Never echoes the server's text.
 */
export function formatWebPushUserMessage(status: number, detail: string): string | null {
  if (status === 503 && /webpush_not_configured/i.test(detail)) {
    return "Web Push is not configured on this Lumogis server.";
  }
  if (status === 401) return statusSentence(401);
  return null;
}
