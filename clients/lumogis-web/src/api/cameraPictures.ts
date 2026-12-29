// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The picture of, and the Frigate link to, one camera event (`/api/v1/house/camera-events/*`).

import { ApiClient, apiErrorFrom } from "./client";
import type { components } from "./generated/openapi";

// Both are POSTs with the event id in the body, so that no access log holds it.
const path = (what: "picture" | "link"): string => `/api/v1/house/camera-events/${what}`;

type CameraEventRequest = components["schemas"]["CameraEventRequest"];

export async function fetchCameraPicture(client: ApiClient, eventId: string): Promise<Blob> {
  const body: CameraEventRequest = { event_id: eventId };
  const res = await client.fetch(path("picture"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    cache: "no-store",
  });
  if (!res.ok) throw await apiErrorFrom(res);
  return res.blob();
}

/** Null when only the server itself can open Frigate's address. */
export async function fetchCameraLink(client: ApiClient, eventId: string): Promise<string | null> {
  const body = await client.postJson<CameraEventRequest, components["schemas"]["CameraEventLink"]>(path("link"), {
    event_id: eventId,
  });
  return body.url ?? null;
}
