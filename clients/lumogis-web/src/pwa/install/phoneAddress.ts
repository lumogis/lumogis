// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — the ONE place that picks the address a phone should open (the Phone page, the tour
// step, the iPhone sheet and the invite QR all ask here). No React.
//
// The typed address (`lumogis:phone-address`) is a device fact: kept on sign-out, and ANY member
// signed in on this browser can write it. So nothing that carries a credential or a token may
// read it (R11): `inviteQrUrl` refuses it.
//
// Order: (1) an https page → its own origin; (2) the household's secure address, when this
// device can open it; (3) a non-loopback page → its own origin (the address the household uses);
// (4) on localhost: a typed address, else — for an admin — the address Core knows.

import type { DetectionUnavailableReason } from "../../api/secureAddress";
import { isLoopbackHost } from "../../api/invites";
import {
  canCheckFromHere,
  findReachableSecureAddress,
  isHomeNetworkHost,
  isSecurePageOrigin,
  isSecureZoneUrl,
} from "../secureAddressCheck";

export type PhoneAddressSource = "https-origin" | "secure-address" | "lan-origin" | "stored" | "admin-prefill";
export type PlainAlternativeSource = "lan-origin" | "stored" | "admin-prefill";

export interface PhoneAddress {
  /** null → the person has to type one (loopback, nothing known). */
  url: string | null;
  source: PhoneAddressSource | null;
  /** Set only when source is "secure-address" and a non-loopback plain address is known. */
  plainAlternative: string | null;
  plainAlternativeSource: PlainAlternativeSource | null;
  /** The household's reachable secure address, when step 2 passed. */
  secureAddress: string | null;
  /** The page is loopback AND neither a typed address nor the admin's address is known. */
  lanUnknown: boolean;
  /** Core said detecting this computer's address cannot work here (Docker Desktop, no helper image). */
  detectionCannotWork: boolean;
  /** The plain address shown has a name, not an IPv4 literal: a phone may not resolve it. */
  hostIsName: boolean;
}

export interface PhoneAddressDeps {
  loc: Pick<Location, "protocol" | "hostname" | "port" | "origin">;
  isAdmin: boolean;
  getPublic: () => Promise<{ url: string | null }>;
  getAdmin: () => Promise<{
    lan_address: string | null;
    suggested_address: string | null;
    detection_unavailable_reason: DetectionUnavailableReason | null;
  }>;
  reachable: (url: string) => Promise<boolean>;
  stored: string | null;
}

export const PHONE_ADDRESS_KEY = "lumogis:phone-address";

const IPV4 = /^\d{1,3}(\.\d{1,3}){3}$/;

/** A host a phone on the home network could open and the address field's label promises (R11). */
function isPhoneReachableHost(url: URL): boolean {
  const host = url.hostname.toLowerCase();
  // IPv6 literals ("[fd00::1]", "[::ffff:8.8.8.8]") are not home-network hosts a person types here.
  if (host.startsWith("[") || host.includes(":")) return false;
  // Loopback is refused before this runs, so `isHomeNetworkHost` here means RFC 1918.
  if (IPV4.test(host)) return isHomeNetworkHost(host);
  if (!host.includes(".")) return host.length > 0; // a single label, like `lumogis-dev`
  if (host.endsWith(".local") || host.endsWith(".home.arpa")) return true;
  return isSecureZoneUrl(url.href);
}

/**
 * "host", "host:port" or "http(s)://host[:port][/]" → "scheme://host[:port]", or null.
 * Accepts only home-network hosts (R11); refuses paths, credentials, query, fragment, loopback.
 */
export function normaliseOrigin(input: string): string | null {
  const text = input.trim();
  if (!text) return null;
  // Without "://", "localhost:8080" would parse as the scheme "localhost:".
  const withScheme = text.includes("://") ? text : `http://${text}`;
  let url: URL;
  try {
    url = new URL(withScheme);
  } catch {
    return null;
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return null;
  if (url.username || url.password) return null;
  if (url.pathname !== "/" || url.search || url.hash) return null;
  if (isLoopbackHost(url.hostname)) return null;
  if (!isPhoneReachableHost(url)) return null;
  return url.origin;
}

/** The base's origin plus the link's path, query and hash. */
export function rebaseOnto(base: string, url: string): string {
  const parsed = new URL(url, "http://placeholder.invalid");
  return `${new URL(base).origin}${parsed.pathname}${parsed.search}${parsed.hash}`;
}

function hostnameOf(url: string): string | null {
  try {
    return new URL(url).hostname;
  } catch {
    return null;
  }
}

/** Core returned an absolute, non-loopback link: `LUMOGIS_PUBLIC_ORIGIN` is pinned to that origin. */
export function isPinnedInviteLink(coreLink: string): boolean {
  if (coreLink.startsWith("/")) return false;
  const host = hostnameOf(coreLink);
  return host !== null && !isLoopbackHost(host);
}

/**
 * The invite QR's link (cases a–d). Never the typed address (R11): any member can write it
 * and it would decide where an admin's invite token goes.
 */
export function inviteQrUrl(coreLink: string, a: PhoneAddress, usePlain: boolean): string | null {
  const relative = coreLink.startsWith("/");
  // (a) Core's pinned origin: it accepts sign-in only there.
  if (isPinnedInviteLink(coreLink)) return coreLink;
  // (b) the secure address (any rebase onto it passes Core's origin check).
  if (a.secureAddress) {
    const plainOk = usePlain && relative && a.plainAlternative !== null && a.plainAlternativeSource !== "stored";
    return rebaseOnto(plainOk ? (a.plainAlternative as string) : a.secureAddress, coreLink);
  }
  // (c) the page's own (https or LAN origin) or Core-known address — never `stored`.
  if (relative && a.url && (a.source === "https-origin" || a.source === "lan-origin" || a.source === "admin-prefill")) {
    return rebaseOnto(a.url, coreLink);
  }
  // (d) nothing safe to point at.
  return null;
}

export function readStoredPhoneAddress(storage?: Storage): string | null {
  try {
    const raw = (storage ?? localStorage).getItem(PHONE_ADDRESS_KEY);
    return raw ? normaliseOrigin(raw) : null;
  } catch {
    return null;
  }
}

export function writeStoredPhoneAddress(value: string | null, storage?: Storage): void {
  try {
    const s = storage ?? localStorage;
    if (value === null) s.removeItem(PHONE_ADDRESS_KEY);
    else s.setItem(PHONE_ADDRESS_KEY, value);
  } catch {
    /* storage blocked: not remembered */
  }
}

function isNameHost(url: string | null): boolean {
  if (!url) return false;
  try {
    return !IPV4.test(new URL(url).hostname);
  } catch {
    return false;
  }
}

type AdminRead = Awaited<ReturnType<PhoneAddressDeps["getAdmin"]>>;

function adminPrefill(admin: AdminRead | null, loc: PhoneAddressDeps["loc"]): string | null {
  const ip = admin?.lan_address ?? admin?.suggested_address ?? null;
  if (!ip) return null;
  const port = loc.port && loc.port !== "80" ? `:${loc.port}` : "";
  return normaliseOrigin(`http://${ip}${port}`);
}

export async function resolvePhoneAddress(d: PhoneAddressDeps): Promise<PhoneAddress> {
  const { loc } = d;
  const loopback = isLoopbackHost(loc.hostname);
  const base: PhoneAddress = {
    url: null,
    source: null,
    plainAlternative: null,
    plainAlternativeSource: null,
    secureAddress: null,
    lanUnknown: false,
    detectionCannotWork: false,
    hostIsName: false,
  };

  // 1 — an https page that is not localhost: its own origin.
  if (isSecurePageOrigin(loc) && !loopback) {
    return { ...base, url: loc.origin, source: "https-origin" };
  }

  // The admin read runs in parallel with the probe, so the 4 s probe and the read do not add up.
  const wantAdmin = loopback && d.isAdmin && d.stored === null;
  const adminPromise: Promise<AdminRead | null> = wantAdmin ? d.getAdmin().catch(() => null) : Promise.resolve(null);
  const securePromise = canCheckFromHere(loc)
    ? findReachableSecureAddress(loc, d.getPublic, { reachable: d.reachable })
    : Promise.resolve(null);
  const [secure, admin] = await Promise.all([securePromise, adminPromise]);

  // The plain address, independent of the secure one (steps 3 and 4).
  let plain: string | null = null;
  let plainSource: PlainAlternativeSource | null = null;
  if (!loopback) {
    plain = loc.origin;
    plainSource = "lan-origin";
  } else if (d.stored) {
    plain = d.stored;
    plainSource = "stored";
  } else {
    const prefill = adminPrefill(admin, loc);
    if (prefill) {
      plain = prefill;
      plainSource = "admin-prefill";
    }
  }
  const lanUnknown = loopback && plain === null;
  const detectionCannotWork =
    admin?.detection_unavailable_reason === "docker_desktop" ||
    admin?.detection_unavailable_reason === "helper_image_missing";

  if (secure) {
    return {
      ...base,
      url: secure,
      source: "secure-address",
      plainAlternative: plain,
      plainAlternativeSource: plainSource,
      secureAddress: secure,
      lanUnknown,
      detectionCannotWork,
      hostIsName: isNameHost(plain),
    };
  }
  return {
    ...base,
    url: plain,
    source: plainSource,
    lanUnknown,
    detectionCannotWork,
    hostIsName: isNameHost(plain),
  };
}
