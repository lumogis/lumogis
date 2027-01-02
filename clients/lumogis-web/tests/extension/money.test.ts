// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import { parsePrice } from "../../extension/src/money";

describe("parsePrice", () => {
  it.each([
    ["$1,200", 1200], ["A$ 80.50", 80.5], ["€ 1.200,00", 1200], ["1 200 €", 1200], ["1\u00a0200\u00a0€", 1200],
    ["£5", 5], ["AU $85.00", 85], ["EUR 45,-", 45], ["CHF 1'250.-", 1250], ["Free", 0], ["Zu verschenken", 0],
    ["$1,200 $1,500", 1200], ["Bike 26 inch\n$90", 90], ["80€", 80],
    ["$450 2019 Trek", 450], ["A$150 2010 model", 150], ["$50 200 km away", 50], ["iPhone 13 €500", 500],
    ["Size 54 £500", 500], ["1.200,- €", 1200], ["150,- €", 150], ["1,200 AUD", 1200], ["80 Euro", 80], ["$2k", 2000],
    ["€ 1 200", 1200], ["1.200 € 2 ans", 1200],
  ])("reads %s", (text, price) => expect(parsePrice(text)).toBe(price));

  it.each(["Call", "", "Free delivery", "5 km away", "2023 model"])("finds no price in %s", (text) =>
    expect(parsePrice(text)).toBeNull(),
  );
});
