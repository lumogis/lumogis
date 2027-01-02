// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The panel's choice of where to search.

import { EBAY_HOSTS } from "../sites";

export const OTHER = "other";

export type SiteChoice = { picked: string; ebay: string; typed: string };

export function defaultEbay(language: string): string {
  const region = language.split("-")[1]?.toLowerCase();
  const ending = region === "au" ? "com.au" : region === "gb" ? "co.uk" : region;
  return EBAY_HOSTS.find((host) => host === `www.ebay.${ending}`) ?? "www.ebay.com";
}

export function chosenHost({ picked, ebay }: SiteChoice): string {
  return picked === "ebay" ? ebay : picked;
}
