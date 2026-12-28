// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Speakers that know who is asking (LUM-1111): the member's own switch, trial and log, and the
// admin's links and household switch. Core decides everything; this module types and calls.

import type { ApiClient } from "./client";
import type { components } from "./generated/openapi";

type S = components["schemas"];
export type SpeakerIdentity = S["SpeakerIdentityResponse"];
export type SpeakerIdentityPut = S["SpeakerIdentityPut"];
export type SpeakerLogRow = S["SpeakerLogRowOut"];
export type SpeakerLogVerdict = S["SpeakerLogReview"]["verdict"];
export type SpeakerTestWindow = S["SpeakerTestWindowPost"]["kind"];
export type SpeakerIdentityAdmin = S["SpeakerIdentityAdminResponse"];
export type SpeakerIdentityAdminPut = S["SpeakerIdentityAdminPut"];
export type SpeakerIdentitySpeakerPut = S["SpeakerIdentitySpeakerPut"];
export type SpeakerLink = S["SpeakerLink"];
export type SpeakerLinkPut = S["SpeakerLinkPut"];
export type SpeakerLinkOptions = S["SpeakerLinkOptions"];

export const MY_SPEAKER_IDENTITY_KEY = ["me", "speaker-identity"] as const;
export const MY_SPEAKER_LOG_KEY = ["me", "speaker-identity", "log"] as const;
export const SPEAKER_IDENTITY_ADMIN_KEY = ["admin", "speaker-identity"] as const;
export const SPEAKER_LINK_OPTIONS_KEY = ["admin", "speaker-identity", "options"] as const;
export const SPEAKER_LOG_PAGE = 50;

const ME = "/api/v1/me/speaker-identity";
const ADMIN = "/api/v1/admin/speaker-identity";
type Empty = Record<string, never>;

export const fetchMySpeakerIdentity = (c: ApiClient) => c.getJson<SpeakerIdentity>(ME);
export const putMySpeakerIdentity = (c: ApiClient, body: SpeakerIdentityPut) =>
  c.putJson<SpeakerIdentityPut, SpeakerIdentity>(ME, body);
export const restartMySpeakerTrial = (c: ApiClient) => c.postJson<Empty, SpeakerIdentity>(`${ME}/trial/restart`, {});
export const startMySpeakerAnswers = (c: ApiClient) => c.postJson<Empty, SpeakerIdentity>(`${ME}/go-live`, {});
export const openSpeakerTestWindow = (c: ApiClient, kind: SpeakerTestWindow) =>
  c.postJson<{ kind: SpeakerTestWindow }, SpeakerIdentity>(`${ME}/test-window`, { kind });

export function fetchMySpeakerLog(c: ApiClient, before?: number): Promise<SpeakerLogRow[]> {
  const from = before === undefined ? "" : `&before=${before}`;
  return c.getJson<SpeakerLogRow[]>(`${ME}/log?limit=${SPEAKER_LOG_PAGE}${from}`);
}

export const reviewSpeakerLogRow = (c: ApiClient, id: number, verdict: SpeakerLogVerdict) =>
  c.postJson<{ verdict: SpeakerLogVerdict }, SpeakerLogRow>(`${ME}/log/${id}/review`, { verdict });

export const fetchSpeakerIdentityAdmin = (c: ApiClient) => c.getJson<SpeakerIdentityAdmin>(ADMIN);
export const putSpeakerIdentityAdmin = (c: ApiClient, body: SpeakerIdentityAdminPut) =>
  c.putJson<SpeakerIdentityAdminPut, SpeakerIdentityAdmin>(ADMIN, body);
export const fetchSpeakerLinkOptions = (c: ApiClient) => c.getJson<SpeakerLinkOptions>(`${ADMIN}/options`);
export const putSpeakerLink = (c: ApiClient, userId: string, body: SpeakerLinkPut) =>
  c.putJson<SpeakerLinkPut, SpeakerIdentityAdmin>(`${ADMIN}/members/${encodeURIComponent(userId)}`, body);
export const putSpeakerIdentitySpeaker = (c: ApiClient, satelliteId: string, body: SpeakerIdentitySpeakerPut) =>
  c.putJson<SpeakerIdentitySpeakerPut, SpeakerIdentityAdmin>(`${ADMIN}/speakers/${encodeURIComponent(satelliteId)}`, body);
