// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

export type {
  InviteAdminRow,
  InviteMintRequest,
  InviteMintResponse,
  InviteOnboardingHint,
  InviteOnboardingHintStored,
  InvitePeekPublic,
  InviteRedeemResponse,
} from "./invitesTypes";
export { INVITE_ONBOARDING_STORAGE_KEY } from "./invitesTypes";

import { INVITE_ONBOARDING_STORAGE_KEY as ONBOARDING_KEY } from "./invitesTypes";

/** Remove the invitee onboarding hint (full sign-out wipe only, LUM-886). */
export function clearInviteOnboardingHint(): void {
  try {
    globalThis.sessionStorage?.removeItem(ONBOARDING_KEY);
  } catch {
    /* storage disabled — nothing to clear */
  }
}

import type { ApiClient } from "./client";
import type {
  InviteAdminRow,
  InviteMintRequest,
  InviteMintResponse,
  InvitePeekPublic,
  InviteRedeemResponse,
} from "./invitesTypes";

/**
 * Core builds the invite link from the pinned `LUMOGIS_PUBLIC_ORIGIN`. With nothing pinned it
 * returns a path (`/invite?token=…`); the address this admin is using in the browser is the one
 * the household uses, so the origin is added here. An absolute URL is left alone.
 */
export function absoluteInviteUrl(url: string): string {
  return url.startsWith("/") ? `${window.location.origin}${url}` : url;
}

/** True for `localhost` and loopback addresses: a link built there only works on this computer. */
export function isLoopbackHost(hostname: string): boolean {
  const h = hostname.toLowerCase().replace(/^\[|\]$/g, "");
  return h === "localhost" || h.endsWith(".localhost") || h === "::1" || /^127(\.\d{1,3}){3}$/.test(h);
}

export async function peekInvite(token: string): Promise<InvitePeekPublic> {
  const res = await fetch(`/api/v1/invites/${encodeURIComponent(token)}`);
  if (!res.ok) {
    let detail = "Invite link is invalid or expired";
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* keep default */
    }
    throw new Error(detail);
  }
  return (await res.json()) as InvitePeekPublic;
}

export async function redeemInvite(
  token: string,
  email: string,
  password: string,
): Promise<InviteRedeemResponse> {
  const res = await fetch(`/api/v1/invites/${encodeURIComponent(token)}/redeem`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!res.ok) {
    let detail = "Redemption failed";
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* keep default */
    }
    throw new Error(detail);
  }
  return (await res.json()) as InviteRedeemResponse;
}

export async function mintAdminInvite(
  client: ApiClient,
  body: { role: "admin" | "user"; allows_shared?: boolean },
): Promise<InviteMintResponse> {
  // ``allows_shared`` defaults to true (server default) until the invite UI
  // exposes the per-user shared-scope choice (LUM-577 follow-up).
  const payload: InviteMintRequest = {
    role: body.role,
    allows_shared: body.allows_shared ?? true,
  };
  return client.postJson<InviteMintRequest, InviteMintResponse>(
    "/api/v1/admin/users/invites",
    payload,
  );
}

export async function listAdminInvites(client: ApiClient): Promise<InviteAdminRow[]> {
  const res = await client.getJson<{ invites: InviteAdminRow[] }>("/api/v1/admin/users/invites");
  return res.invites;
}

export async function revokeAdminInvite(client: ApiClient, inviteId: string): Promise<void> {
  await client.delete(`/api/v1/admin/users/invites/${encodeURIComponent(inviteId)}`);
}
