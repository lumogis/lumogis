// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import type { JSX } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

import { COPY } from "../copy";
import { EBAY_HOSTS, FACEBOOK_HOST, GUMTREE_HOST, siteName } from "../sites";
import { OTHER, type SiteChoice } from "./siteChoice";

export function SitePicker({
  choice,
  allowed,
  onChange,
  onRemove,
}: {
  choice: SiteChoice;
  allowed: string[];
  onChange: (next: SiteChoice) => void;
  onRemove: (host: string) => void;
}): JSX.Element {
  const others = allowed.filter((h) => h !== FACEBOOK_HOST && h !== GUMTREE_HOST && !EBAY_HOSTS.includes(h));
  const rows = [
    { value: FACEBOOK_HOST, host: FACEBOOK_HOST, name: siteName(FACEBOOK_HOST) },
    { value: "ebay", host: choice.ebay, name: "eBay" },
    { value: GUMTREE_HOST, host: GUMTREE_HOST, name: "Gumtree" },
    ...others.map((host) => ({ value: host, host, name: host })),
    { value: OTHER, host: "", name: COPY.anotherSite },
  ];
  return (
    <fieldset className="m-0 flex flex-col gap-0.5 border-0 p-0">
      <legend className="mb-1 p-0 text-sm font-medium">{COPY.where}</legend>
      {rows.map((row) => (
        <div key={row.value} className="flex min-h-9 items-center gap-2">
          <label className="flex min-w-0 flex-1 items-center gap-2 text-sm">
            <input
              type="radio"
              name="site"
              className="size-4 accent-[var(--lumogis-accent)]"
              checked={choice.picked === row.value}
              onChange={() => onChange({ ...choice, picked: row.value })}
            />
            <span className="min-w-0 break-words">{row.name}</span>
          </label>
          {allowed.includes(row.host) ? (
            <Button type="button" variant="ghost" size="xs" aria-label={COPY.removeSite(row.name)} onClick={() => onRemove(row.host)}>
              {COPY.remove}
            </Button>
          ) : null}
        </div>
      ))}
      {choice.picked === "ebay" ? (
        <div className="mt-1 flex flex-col gap-1.5">
          <Label htmlFor="ebay">{COPY.ebayCountry}</Label>
          <select
            id="ebay"
            className="h-9 rounded-lg border border-input bg-field px-2 text-sm text-foreground"
            value={choice.ebay}
            onChange={(e) => onChange({ ...choice, ebay: e.target.value })}
          >
            {EBAY_HOSTS.map((host) => (
              <option key={host}>{host}</option>
            ))}
          </select>
        </div>
      ) : null}
      {choice.picked === OTHER ? (
        <div className="mt-1 flex flex-col gap-1.5">
          <Label htmlFor="other-site">{COPY.anotherSiteAddress}</Label>
          <Input id="other-site" value={choice.typed} onChange={(e) => onChange({ ...choice, typed: e.target.value })} />
        </div>
      ) : null}
    </fieldset>
  );
}
