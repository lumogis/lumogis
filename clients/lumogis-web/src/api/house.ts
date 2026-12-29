// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Apps → Home Assistant (LUM-908): the only write path for the household's
// Home Assistant and Frigate connections. The generic connected-service forms refuse both
// with 422 `use_house_admin`. The token and the password are write-only: no response
// carries them, so a form field for either is never prefilled.

import type { ApiClient } from "./client";

const BASE = "/api/v1/admin/house";

export interface HomeAssistantPublic {
  configured: boolean;
  enabled: boolean;
  base_url: string | null;
  updated_at: string | null;
  updated_by: string | null;
}

export interface FrigatePublic {
  configured: boolean;
  enabled: boolean;
  base_url: string | null;
  signs_in: boolean;
  certificate_pinned: boolean;
  fingerprint_sha256: string | null;
  excluded_cameras: string[];
  /** The pinned certificate stopped matching: an admin has to confirm it again. */
  needs_attention: boolean;
  updated_at: string | null;
}

/** Talk's use of Home Assistant's speech recognition (LUM-1216). */
export interface HomeAssistantSpeech {
  enabled: boolean;
  /** `null` when Home Assistant is not connected or off. */
  state: "ready" | "none" | "online_only" | "remote" | "unreadable" | "paused" | "stt_off" | "other_language" | null;
  assistant: string | null;
  language: string | null;
}

export interface HousePublic {
  home_assistant: HomeAssistantPublic;
  frigate: FrigatePublic;
  /** LUM-907: what the speaker feature needs, computed by Core. */
  speakers_model_tools: boolean;
  speakers_model_reason: "no_local_model" | "no_tool_support" | null;
  speakers_need_sign_in: boolean;
  rooms_level: "full" | "entities_only" | "none" | null;
  speech: HomeAssistantSpeech;
}

export type HouseVerdictCode =
  | "verified"
  | "auth_failed"
  | "unreachable"
  | "invalid_config"
  | "not_configured"
  | "disabled"
  | "certificate_unconfirmed"
  | "certificate_changed"
  | "tls_failed";

export interface HouseTestResult {
  ok: boolean | null;
  code: HouseVerdictCode;
  detail: string;
  admin_token: boolean;
  fingerprint_sha256: string | null;
  version: string | null;
  time_zone: string | null;
  known_cameras: string[] | null;
  known_cameras_source: "config" | "recent_events" | null;
}

export interface HomeAssistantPutBody {
  base_url: string;
  /** Omit to keep the stored token; a first save needs it. */
  token?: string;
}

export interface FrigatePutBody {
  base_url: string;
  /** Omit to keep the stored sign-in; "" clears it. */
  username?: string;
  /** Omit to keep the stored password. */
  password?: string;
  excluded_cameras: string[];
}

export type HouseKind = "home-assistant" | "frigate";

export const HOUSE_QUERY_KEY = ["admin", "house"] as const;

export function fetchHouse(client: ApiClient): Promise<HousePublic> {
  return client.getJson<HousePublic>(BASE);
}

export function putHomeAssistant(client: ApiClient, body: HomeAssistantPutBody): Promise<HousePublic> {
  return client.putJson<HomeAssistantPutBody, HousePublic>(`${BASE}/home-assistant`, body);
}

export function putFrigate(client: ApiClient, body: FrigatePutBody): Promise<HousePublic> {
  return client.putJson<FrigatePutBody, HousePublic>(`${BASE}/frigate`, body);
}

export function setHouseEnabled(client: ApiClient, kind: HouseKind, enabled: boolean): Promise<HousePublic> {
  return client.putJson<{ enabled: boolean }, HousePublic>(`${BASE}/${kind}/enabled`, { enabled });
}

export function setHouseSpeech(client: ApiClient, enabled: boolean): Promise<HousePublic> {
  return client.putJson<{ enabled: boolean }, HousePublic>(`${BASE}/home-assistant/speech`, { enabled });
}

export function removeHouse(client: ApiClient, kind: HouseKind): Promise<HousePublic> {
  return client.delete<HousePublic>(`${BASE}/${kind}`);
}

export function testHouse(client: ApiClient, kind: HouseKind): Promise<HouseTestResult> {
  return client.postJson<Record<string, never>, HouseTestResult>(`${BASE}/${kind}/test`, {});
}

export function confirmFrigateCertificate(client: ApiClient, fingerprint: string): Promise<HousePublic> {
  return client.postJson<{ fingerprint_sha256: string }, HousePublic>(`${BASE}/frigate/certificate`, {
    fingerprint_sha256: fingerprint,
  });
}
