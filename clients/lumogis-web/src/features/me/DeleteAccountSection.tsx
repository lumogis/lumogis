// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Profile → "Delete my account" (LUM-188): the export is offered first, then the
// password confirms. POST /api/v1/me/delete-account, then the normal logout().
import { useMutation, useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";

import { ApiError } from "../../api/client";
import { deleteMyAccount } from "../../api/passwordManagement";
import { listMySharedItems } from "../../api/sharedItems";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "@/components/page/ErrorAlert";
import { PageSection } from "@/components/page/PageSection";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { help } from "@/copy/help";
import { sharedItemsConsequence } from "./sharedItemsConsequence";
import { useExportDownload } from "./useExportDownload";

const FLASH_DONE = "Your account and your data were deleted.";
const FLASH_PARTIAL =
  "Your account was deleted. Part of your data could not be reached just now; Lumogis keeps trying until it is gone.";

function errorText(e: unknown): string {
  if (e instanceof ApiError && e.status === 503 && e.detail.includes("single-user")) {
    return "Accounts cannot be deleted while sign-in is off on this Lumogis.";
  }
  // No answer, or one that broke off: the account may be gone, so do not say "nothing was deleted".
  if (!(e instanceof ApiError) || e.status >= 500) {
    return "Something went wrong, and we could not tell whether your account was deleted. Try to sign in again to find out.";
  }
  if (e.status === 403) return "That password is not right. Nothing was deleted.";
  if (e.status === 400) {
    return "You are the only admin, so this account cannot be deleted. Make someone else an admin first.";
  }
  if (e.status === 409) {
    return "This account owns the household's watched folders, so it cannot be deleted yet. An admin has to name another member in the .env file first (INBOX_OWNER_USER_ID and INGEST_PATHS_OWNER_USER_ID; the value default means the first admin). They find user IDs under Settings → Members and invites.";
  }
  return "Could not delete your account. Nothing was deleted. Try again.";
}

export function DeleteAccountSection(): JSX.Element {
  const { client, logout, user } = useAuth();
  const passwordId = useId();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const backup = useExportDownload();

  const sharedQ = useQuery({
    queryKey: ["me", "shared-items"],
    queryFn: () => listMySharedItems(client),
    enabled: open,
  });

  const mut = useMutation({
    mutationFn: () => deleteMyAccount(client, password),
    onSuccess: async (receipt) => {
      // Before any await, so no later 401 can pre-empt it.
      try {
        sessionStorage.setItem(
          "lumogis_login_flash",
          receipt.status === "complete" ? FLASH_DONE : FLASH_PARTIAL,
        );
      } catch {
        /* ignore quota / privacy mode */
      }
      setOpen(false);
      await logout();
    },
    onError: (e: unknown) => setError(errorText(e)),
  });

  function onOpenChange(next: boolean): void {
    // A pending call cannot be orphaned by closing the dialog.
    if (!next && mut.isPending) return;
    setError(null);
    setPassword("");
    setOpen(next);
  }

  return (
    <PageSection title="Delete my account" description={help.profile.deleteAccount}>
      <Button
        type="button"
        variant="destructive"
        size="lg"
        data-testid="delete-account-open"
        onClick={() => onOpenChange(true)}
      >
        Delete my account…
      </Button>
      <AlertDialog open={open} onOpenChange={onOpenChange}>
        <AlertDialogContent
          initialFocus={() =>
            document.querySelector<HTMLElement>('[data-testid="delete-account-export"]')
          }
        >
          <form
            className="contents"
            onSubmit={(e) => {
              e.preventDefault();
              if (mut.isPending || password === "") return;
              setError(null);
              mut.mutate();
            }}
          >
            <AlertDialogHeader>
              <AlertDialogTitle>Delete your account and all your data?</AlertDialogTitle>
              <AlertDialogDescription render={<div />}>
                <p className="m-0">
                  Your documents, chats, notes, mail, entries and connections are deleted from
                  Lumogis. This cannot be undone. Backups made before today keep a copy until they
                  are replaced.
                </p>
                <p className="m-0 mt-2" data-testid="delete-account-facts">
                  The facts about you are deleted too, also the ones you shared with the household.
                </p>
                {user?.role === "admin" && (
                  <p className="m-0 mt-2" data-testid="delete-account-speakers">
                    If you made a speaker token, those speakers stop answering until another admin
                    makes a new one.
                  </p>
                )}
                <p className="m-0 mt-2" data-testid="delete-account-shared">
                  {sharedItemsConsequence(sharedQ.isSuccess ? sharedQ.data.items.length : null)}
                </p>
              </AlertDialogDescription>
            </AlertDialogHeader>
            <div className="flex flex-col gap-2">
              <p className="m-0 text-sm">
                Download your data first if you want to keep it. The README.txt in the ZIP names any
                file that did not fit.
              </p>
              <div>
                <Button
                  type="button"
                  variant="outline"
                  data-testid="delete-account-export"
                  disabled={backup.pending || mut.isPending}
                  onClick={() => void backup.download()}
                >
                  {backup.pending ? "Preparing…" : "Download my data"}
                </Button>
              </div>
              <ErrorAlert error={backup.error} />
              {backup.started && (
                <p role="status" className="m-0 text-sm text-muted-foreground">
                  Download started. Check that you have the file before you go on.
                </p>
              )}
            </div>
            <div className="grid gap-2">
              <Label htmlFor={passwordId}>Your password</Label>
              <Input
                id={passwordId}
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            {error && (
              <p role="alert" className="m-0 text-sm text-destructive">
                {error}
              </p>
            )}
            <AlertDialogFooter>
              <AlertDialogCancel type="button" disabled={mut.isPending}>
                Cancel
              </AlertDialogCancel>
              <Button
                type="submit"
                variant="destructiveSolid"
                data-testid="delete-account-confirm"
                disabled={mut.isPending || backup.pending || password === ""}
              >
                {mut.isPending ? "Deleting…" : "Delete my account"}
              </Button>
            </AlertDialogFooter>
          </form>
        </AlertDialogContent>
      </AlertDialog>
    </PageSection>
  );
}
