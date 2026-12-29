// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The sites a member has allowed: Chrome's own list of the extension's permissions.

import { COPY } from "./copy";
import { bareHost, FACEBOOK_HOST, recipeFor, siteHosts } from "./sites";

const pattern = (host: string): string => `https://${host}/*`;

export async function allowedSites(homeHost: string | null): Promise<string[]> {
  const { origins = [] } = await chrome.permissions.getAll();
  const hosts = origins
    .map((origin) => /^https:\/\/([^/*]+)\/\*$/.exec(origin)?.[1])
    .filter((host): host is string => !!host && host !== homeHost);
  // A typed site is allowed with and without "www."; it is listed once.
  const twice = (host: string): boolean => host.startsWith("www.") && !recipeFor(host) && hosts.includes(bareHost(host));
  return [...new Set(hosts.filter((h) => !twice(h)))].sort();
}

/** Call straight from a button press. */
export function allowSite(host: string): Promise<boolean> {
  return chrome.permissions.request({ origins: siteHosts(host).map(pattern) });
}

export function removeSite(host: string): Promise<boolean> {
  return chrome.permissions.remove({ origins: siteHosts(host).map(pattern) }).catch(() => false);
}

/** The host of a typed address, or a sentence saying why it can't be searched. */
export function siteFromInput(input: string, homeHost: string | null): { host: string } | { error: string } {
  const text = input.trim();
  let url: URL;
  try {
    url = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(text) ? text : `https://${text}`);
  } catch {
    return { error: COPY.siteNotAnAddress };
  }
  let host = url.hostname.replace(/\.$/, "");
  if (url.protocol !== "https:" || url.port || url.username) return { error: COPY.siteNeedsHttps };
  // URL writes every form of a number address as dotted digits or in brackets.
  const numbers = /^[\d.]+$/.test(host) || host.startsWith("[");
  if (numbers || host === "localhost" || !host.includes(".")) return { error: COPY.siteNotAnAddress };
  if (homeHost !== null && bareHost(host) === bareHost(homeHost)) return { error: COPY.siteIsHome };
  // A known site typed in its short form.
  if (host === "m.facebook.com") host = FACEBOOK_HOST;
  else if (recipeFor(`www.${host}`)) host = `www.${host}`;
  return { host };
}
