// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Text from a page is only ever shown as text; a link is only an address that passed the check.

import type { JSX } from "react";

import { COPY, REASONS, WARNINGS } from "../copy";
import type { Offer } from "../types";

const LINK = "text-accent-text underline underline-offset-2";

function Links({ links }: { links: string[] }): JSX.Element {
  return (
    <div className="flex flex-wrap gap-x-3">
      {links.map((link, i) => (
        <a key={link} href={link} target="_blank" rel="noopener noreferrer" className={LINK}>
          {i === 0 ? COPY.open : COPY.openOther}
        </a>
      ))}
    </div>
  );
}

export function OfferList({ offers }: { offers: Offer[] }): JSX.Element {
  return (
    <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0">
      {offers.map((offer, i) => (
        <li key={offer.links[0] ?? i} className="flex flex-col gap-1 py-2.5 text-sm">
          <div className="font-semibold break-words">{offer.title}</div>
          {offer.priceText || offer.price !== null ? (
            <div className="text-base break-words whitespace-pre-line">{offer.priceText || offer.price}</div>
          ) : null}
          {offer.reason ? <div className="text-muted-foreground">{REASONS[offer.reason]}</div> : null}
          {offer.warnings.map((warning) => (
            <div key={warning} className="text-warning">
              {WARNINGS[warning]}
            </div>
          ))}
          <Links links={offer.links} />
        </li>
      ))}
    </ul>
  );
}
