// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import type { Reason, Warning } from "./judge";

export type Card = { address: string; title: string; priceText: string };
export type PageText = { title: string; text: string; cut?: boolean };

export type OfferFields = {
  what_is_offered: string;
  kind: "for_sale" | "wanted" | "rental" | "parts_only";
  already_sold: boolean;
  works: "yes" | "small_repair" | "no" | "not_said";
  total_price: number | null;
  fits_wish: boolean;
  asks_payment_elsewhere: boolean;
  text_aimed_at_assistants: boolean;
};

/** `searches`: this Lumogis takes searches from chat; an older one leaves it out. */
export type BrowserStatus = { api: number; model: string | null; model_tested: boolean; searches?: boolean };

export type Offer = {
  title: string;
  priceText: string;
  price: number | null;
  links: string[];
  /** Set when the offer is left out. */
  reason?: Reason;
  warnings: Warning[];
};
