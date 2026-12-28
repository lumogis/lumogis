// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { createContext, useContext } from "react";

import { useAuth } from "../../auth/AuthProvider";

export const SignOutRequestContext = createContext<(() => void) | null>(null);

/**
 * What every "Sign out" button calls: `SignOutGuard` first asks about notes that are only on this
 * device. Outside the guard it signs out at once.
 */
export function useRequestSignOut(): () => void {
  const guarded = useContext(SignOutRequestContext);
  const { logout } = useAuth();
  return guarded ?? (() => void logout());
}
