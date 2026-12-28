// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import type { ApiClient } from "./client";

/** The four privacy levels, strictest first. */
export type InstancePrivacyMode = "local_only" | "allow_lookups" | "allow_cleaned" | "allow_cloud";
export type PrivacyUserRestriction = "inherit" | "allow_cleaned" | "allow_lookups" | "local_only";

export interface InstancePrivacySettings {
  privacy_mode: InstancePrivacyMode;
  privacy_effective: InstancePrivacyMode;
}

export interface MePrivacyModeResponse {
  instance: InstancePrivacySettings;
  user_restriction: PrivacyUserRestriction;
  privacy_effective: InstancePrivacyMode;
  /** Levels at or below the household's, strictest first. */
  choices: InstancePrivacyMode[];
  /** LUM-1127: health questions may go online with names and numbers hidden. An older Core omits it. */
  health_online?: boolean;
}

export interface AdminSettingsPrivacy {
  privacy_mode: InstancePrivacyMode;
  privacy_effective: InstancePrivacyMode;
  /** Levels the household can be set to now, strictest first (LUM-1125). */
  privacy_choices?: InstancePrivacyMode[];
  /** Offer the cleaned level once to a household that already allows online AI. */
  privacy_cleaned_offer?: boolean;
  /** What "Online AI, cleaned" needs (LUM-1128); null or missing from an older Core. */
  privacy_text_cleaner?: "on" | "off" | "low_memory" | null;
}

export async function fetchMePrivacyMode(client: ApiClient): Promise<MePrivacyModeResponse> {
  return client.getJson<MePrivacyModeResponse>("/api/v1/me/privacy-mode");
}

export async function patchMePrivacyMode(
  client: ApiClient,
  body: { user_restriction: PrivacyUserRestriction } | { health_online: boolean },
): Promise<MePrivacyModeResponse> {
  return client.patchJson<typeof body, MePrivacyModeResponse>("/api/v1/me/privacy-mode", body);
}

export async function fetchAdminSettings(client: ApiClient): Promise<AdminSettingsPrivacy & Record<string, unknown>> {
  return client.getJson("/settings");
}

export async function putAdminPrivacySettings(
  client: ApiClient,
  body: { privacy_mode?: InstancePrivacyMode },
): Promise<AdminSettingsPrivacy & Record<string, unknown>> {
  return client.putJson<typeof body, AdminSettingsPrivacy & Record<string, unknown>>("/settings", body);
}
