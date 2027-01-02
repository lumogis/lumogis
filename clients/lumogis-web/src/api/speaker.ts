// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Home Assistant speakers (LUM-907, narrowed by LUM-1120): what a speaker asks an admin to
// approve, and the admin's speaker credential and settings. A speaker never hands a question to
// a phone any more. Core computes every state and every sentence of an approval; this module only
// types and calls the routes.

import type { ApiClient } from "./client";

export type SpeakerRequestState = "open" | "claimed" | "done" | "declined" | "expired" | "failed";

export interface SpeakerRequestView {
  id: string;
  kind: "action";
  state: SpeakerRequestState;
  action_words: string | null;
  /** Every device the request would operate, while it is open. */
  devices: { name: string; change: string }[];
  utterance: string | null;
  reason: "read_outside" | "ask_mode" | null;
  speaker_label: string;
  created_at: string;
  expires_at: string;
}

export interface SpeakerTokenPublic {
  id: string;
  label: string;
  created_at: string;
  last_used_at: string | null;
}

export interface SpeakerTokenMinted extends SpeakerTokenPublic {
  /** Shown once. */
  token: string;
}

export interface SpeakerSettings {
  operate_mode: "DO" | "ASK";
  off_limits_entities: string[];
  always_off_limits: string[];
}

export interface SpeakerPublic {
  satellite_id: string;
  area_id: string | null;
  label: string;
  last_seen: string;
}

/** What the line at the top of the page needs: never what was asked. */
export interface SpeakerRequestOpen {
  id: string;
  expires_at: string;
}

export const OPEN_SPEAKER_REQUESTS_KEY = ["speaker-requests-open"] as const;
export const speakerRequestKey = (id: string) => ["speaker-request", id] as const;
export const SPEAKER_TOKENS_KEY = ["admin", "house", "speaker-tokens"] as const;
export const SPEAKER_SETTINGS_KEY = ["admin", "house", "speaker-settings"] as const;
export const SPEAKERS_KEY = ["admin", "house", "speakers"] as const;

const REQ = "/api/v1/speaker-requests";
const ADMIN = "/api/v1/admin/house";

export function fetchOpenSpeakerRequests(client: ApiClient): Promise<{ requests: SpeakerRequestOpen[] }> {
  return client.getJson<{ requests: SpeakerRequestOpen[] }>(REQ);
}

export function fetchSpeakerRequest(client: ApiClient, id: string): Promise<SpeakerRequestView> {
  return client.getJson<SpeakerRequestView>(`${REQ}/${encodeURIComponent(id)}`);
}

/** `partial`: some of it was not done, and `words` names the rest. */
export interface SpeakerApproval {
  done: boolean;
  words: string;
  partial?: boolean;
}

export function approveSpeakerRequest(client: ApiClient, id: string): Promise<SpeakerApproval> {
  return client.postJson<Record<string, never>, SpeakerApproval>(
    `${REQ}/${encodeURIComponent(id)}/approve`,
    {},
  );
}

export function declineSpeakerRequest(client: ApiClient, id: string): Promise<{ declined: boolean }> {
  return client.postJson<Record<string, never>, { declined: boolean }>(`${REQ}/${encodeURIComponent(id)}/decline`, {});
}

export function fetchSpeakerTokens(client: ApiClient): Promise<SpeakerTokenPublic[]> {
  return client.getJson<SpeakerTokenPublic[]>(`${ADMIN}/speaker-tokens`);
}

export function mintSpeakerToken(client: ApiClient, label: string): Promise<SpeakerTokenMinted> {
  return client.postJson<{ label: string }, SpeakerTokenMinted>(`${ADMIN}/speaker-tokens`, { label });
}

export function revokeSpeakerToken(client: ApiClient, id: string): Promise<void> {
  return client.delete<void>(`${ADMIN}/speaker-tokens/${encodeURIComponent(id)}`);
}

export function fetchSpeakerSettings(client: ApiClient): Promise<SpeakerSettings> {
  return client.getJson<SpeakerSettings>(`${ADMIN}/speaker-settings`);
}

export function putSpeakerSettings(
  client: ApiClient,
  body: { operate_mode: "DO" | "ASK"; off_limits_entities: string[] },
): Promise<SpeakerSettings> {
  return client.putJson<typeof body, SpeakerSettings>(`${ADMIN}/speaker-settings`, body);
}

export function fetchSpeakers(client: ApiClient): Promise<SpeakerPublic[]> {
  return client.getJson<SpeakerPublic[]>(`${ADMIN}/speakers`);
}

export function putSpeaker(
  client: ApiClient,
  satelliteId: string,
  body: { label: string },
): Promise<SpeakerPublic> {
  return client.putJson<typeof body, SpeakerPublic>(`${ADMIN}/speakers/${encodeURIComponent(satelliteId)}`, body);
}
