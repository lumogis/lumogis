// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Profile → "Sign out everywhere" (LUM-917). One confirmation, then the existing
// POST /api/v1/me/logout-all, then the normal logout() (LUM-886 / ADR 242 wipe).
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError } from "../../api/client";
import type { McpTokenRow } from "../../api/mcpTokens";
import { signOutEverywhere } from "../../api/passwordManagement";
import { useAuth } from "../../auth/AuthProvider";
import { PageSection } from "@/components/page/PageSection";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { help } from "@/copy/help";
import { isBrowserKey, isDeviceKey, isPhoneKey, signOutEverywhereConsequence } from "./mcpTokenDisplay";

const FLASH = "Signed out on every device. Sign in again to continue.";
const ERR_FAILED = "Could not sign out everywhere. Nothing was changed. Try again.";
const ERR_AUTH_OFF = "Sign-in is off on this Lumogis, so there is nothing to sign out of.";
// No answer arrived, so the server may have committed: do not say "nothing was changed".
const ERR_NO_ANSWER =
  "Lumogis did not answer, so we could not tell whether you were signed out. Try again.";

export function SignOutEverywhereSection(): JSX.Element {
  const { client, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Same key and URL as MeProfileView / MeMcpTokensView, so the cache is shared. Fetched only
  // once the dialog opens; the confirm action does not wait for it.
  const tokensQ = useQuery({
    queryKey: ["mcp", "me"],
    queryFn: () => client.getJson<McpTokenRow[]>("/api/v1/me/mcp-tokens"),
    enabled: open,
  });
  const activeTokens = tokensQ.isSuccess ? tokensQ.data.filter((t) => !isDeviceKey(t)).length : null;
  const phoneKeys = tokensQ.data?.filter(isPhoneKey).length ?? 0;
  const browserKeys = tokensQ.data?.filter(isBrowserKey).length ?? 0;

  const mut = useMutation({
    mutationFn: () => signOutEverywhere(client),
    onSuccess: async () => {
      // Written before any await, so no later 401 can pre-empt it. No invalidateQueries: the
      // ["mcp","me"] observer would refetch with a token the server just revoked; logout()
      // wipes the query cache anyway.
      try {
        sessionStorage.setItem("lumogis_login_flash", FLASH);
      } catch {
        /* ignore quota / privacy mode */
      }
      setOpen(false);
      await logout();
    },
    onError: (e: unknown) => {
      if (e instanceof ApiError) {
        // 503 also means "database busy" (nothing was revoked, try again), so only the route's
        // own auth-off detail gets the "nothing to sign out of" copy.
        setError(e.status === 503 && e.detail.includes("AUTH_ENABLED") ? ERR_AUTH_OFF : ERR_FAILED);
        return;
      }
      setError(ERR_NO_ANSWER);
    },
  });

  function onOpenChange(next: boolean): void {
    // A pending call cannot be orphaned by closing the dialog.
    if (!next && mut.isPending) return;
    setError(null);
    setOpen(next);
  }

  return (
    <PageSection title="Sign out everywhere" description={help.profile.signOutEverywhere}>
      <Button
        type="button"
        variant="destructive"
        size="lg"
        data-testid="sign-out-everywhere-open"
        onClick={() => onOpenChange(true)}
      >
        Sign out everywhere…
      </Button>
      <AlertDialog open={open} onOpenChange={onOpenChange}>
        <AlertDialogContent
          initialFocus={() =>
            document.querySelector<HTMLElement>('[data-slot="alert-dialog-cancel"]')
          }
        >
          <AlertDialogHeader>
            <AlertDialogTitle>Sign out on every device?</AlertDialogTitle>
            <AlertDialogDescription render={<div />}>
              <p className="m-0" data-testid="sign-out-everywhere-consequence">
                {signOutEverywhereConsequence(activeTokens, phoneKeys, browserKeys)}
              </p>
            </AlertDialogDescription>
          </AlertDialogHeader>
          {error && (
            <p role="alert" className="m-0 text-sm text-destructive">
              {error}
            </p>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={mut.isPending}>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructiveSolid"
              data-testid="sign-out-everywhere-confirm"
              disabled={mut.isPending}
              onClick={() => {
                setError(null);
                mut.mutate();
              }}
            >
              {mut.isPending ? "Signing out…" : "Sign out everywhere"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </PageSection>
  );
}
