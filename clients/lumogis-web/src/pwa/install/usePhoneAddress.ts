// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — React Query around `resolvePhoneAddress`. The answer can be up to 5 minutes stale
// (a secure address turned on in another tab shows on the next mount of the Phone page, which
// passes `refetchOnMount: "always"`). `status` is `isPending` only, never `isFetching`, and
// `keepPreviousData` keeps the last answer across a key change, so a refresh or Save/Forget
// never flips it back to pending and never unmounts the form (R12).

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";

import { fetchPublicSecureAddress, fetchSecureAddress } from "../../api/secureAddress";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { checkReachable } from "../secureAddressCheck";
import {
  normaliseOrigin,
  readStoredPhoneAddress,
  resolvePhoneAddress,
  writeStoredPhoneAddress,
  type PhoneAddress,
} from "./phoneAddress";

export const PHONE_ADDRESS_QUERY_KEY = ["phone-address"] as const;

/** Every use on the page follows one typed address, also where it can't be kept (storage blocked). */
const storedListeners = new Set<(origin: string | null) => void>();

function changeStored(origin: string | null): void {
  writeStoredPhoneAddress(origin);
  storedListeners.forEach((tell) => tell(origin));
}

const PENDING: PhoneAddress = {
  url: null,
  source: null,
  plainAlternative: null,
  plainAlternativeSource: null,
  secureAddress: null,
  lanUnknown: false,
  detectionCannotWork: false,
  hostIsName: false,
};

export interface UsePhoneAddressOptions {
  /** Default true. While false: `status` is "pending" and nothing is requested. */
  enabled?: boolean;
  refetchOnMount?: boolean | "always";
}

export interface UsePhoneAddress {
  refresh: () => Promise<void>;
  status: "pending" | "ready";
  /** True while `address` is the previous key's answer, kept on screen until the new one lands. */
  isPlaceholder: boolean;
  address: PhoneAddress;
  /** The "use the home network address instead" switch (page state, not stored). */
  usePlain: boolean;
  setUsePlain: (b: boolean) => void;
  effectiveUrl: string | null;
  /** Phone page only: validates, remembers on this device, and re-resolves. */
  saveTyped: (raw: string) => "ok" | "invalid";
  clearTyped: () => void;
}

export function usePhoneAddress(opts: UsePhoneAddressOptions = {}): UsePhoneAddress {
  const { client } = useAuth();
  const isAdmin = useUser()?.role === "admin";
  const qc = useQueryClient();
  const [stored, setStored] = useState<string | null>(() => readStoredPhoneAddress());
  useEffect(() => {
    storedListeners.add(setStored);
    return () => void storedListeners.delete(setStored);
  }, []);
  const [usePlain, setUsePlain] = useState(false);

  const query = useQuery({
    queryKey: [...PHONE_ADDRESS_QUERY_KEY, window.location.origin, isAdmin, stored],
    queryFn: () =>
      resolvePhoneAddress({
        loc: window.location,
        isAdmin,
        getPublic: () => fetchPublicSecureAddress(client),
        getAdmin: () => fetchSecureAddress(client),
        reachable: (u) => checkReachable(u),
        stored,
      }),
    staleTime: 5 * 60_000,
    retry: false,
    enabled: opts.enabled ?? true,
    refetchOnMount: opts.refetchOnMount ?? true,
    placeholderData: keepPreviousData,
  });

  const address = query.data ?? PENDING;
  const refresh = useCallback(() => qc.invalidateQueries({ queryKey: PHONE_ADDRESS_QUERY_KEY }), [qc]);

  const saveTyped = useCallback((raw: string): "ok" | "invalid" => {
    const origin = normaliseOrigin(raw);
    if (origin === null) return "invalid";
    changeStored(origin);
    return "ok";
  }, []);

  const clearTyped = useCallback(() => {
    changeStored(null);
  }, []);

  return {
    refresh,
    status: opts.enabled === false || query.isPending ? "pending" : "ready",
    isPlaceholder: query.isPlaceholderData,
    address,
    usePlain,
    setUsePlain,
    effectiveUrl: usePlain && address.plainAlternative ? address.plainAlternative : address.url,
    saveTyped,
    clearTyped,
  };
}
