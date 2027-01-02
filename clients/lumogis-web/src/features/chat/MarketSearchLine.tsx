// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The line under an answer whose marketplace search the member's browser still has to do or is
// doing (LUM-1211).

import type { JSX } from "react";

import type { ApiClient } from "../../api/client";
import { stopBrowserSearch, type ActiveSearch } from "../../api/conversations";
import { RunLine } from "./RunLine";

const SITES: Record<ActiveSearch["site"], string> = { facebook: "Facebook Marketplace", ebay: "eBay", gumtree: "Gumtree" };

function words({ state, site, done, total }: ActiveSearch): string {
  if (state === "waiting") return "Waiting for the browser on your computer…";
  if (total === 0) return `Searching ${SITES[site]}…`;
  return `Reading offer ${Math.min(done + 1, total)} of ${total}`;
}

export function MarketSearchLine({
  client,
  search,
  onStopped,
}: {
  client: ApiClient;
  search: ActiveSearch;
  onStopped: () => void;
}): JSX.Element {
  return (
    <RunLine
      testId="market-search-line"
      id={search.id}
      words={words(search)}
      failedWords="Couldn't stop the search. Try again."
      stop={() => stopBrowserSearch(client, search.id)}
      onStopped={onStopped}
    />
  );
}
