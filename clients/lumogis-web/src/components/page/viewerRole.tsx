// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Whether the signed-in viewer is an admin (LUM-1016). A plain context, kept out
// of AuthProvider on purpose: 23 test files mock that module with factories that
// export only useAuth/useUser, so a kit component importing a new AuthProvider
// export would break them. Outside any provider (the error boundary, tests that
// mock AuthProvider) the answer is false, so raw error details stay hidden.

import { createContext, useContext, type ReactNode } from "react";

const ViewerRoleContext = createContext<boolean>(false);

export function ViewerRoleProvider({ isAdmin, children }: { isAdmin: boolean; children: ReactNode }): JSX.Element {
  return <ViewerRoleContext.Provider value={isAdmin}>{children}</ViewerRoleContext.Provider>;
}

/** false outside any provider. */
// eslint-disable-next-line react-refresh/only-export-components -- the provider and its hook travel together
export function useIsAdmin(): boolean {
  return useContext(ViewerRoleContext);
}
