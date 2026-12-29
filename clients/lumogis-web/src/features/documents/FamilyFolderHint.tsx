// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-893: one line in the Library for an admin who has not decided about the family
// folder yet. "Not now" is remembered in this browser; the setting stays undecided.

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { FAMILY_FOLDER_QUERY_KEY, fetchFamilyFolder } from "../../api/familyFolder";
import { useAuth } from "../../auth/AuthProvider";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";

export const FAMILY_HINT_DISMISS_KEY = "lumogis:family-folder-hint-dismissed";

function dismissed(): boolean {
  try {
    return localStorage.getItem(FAMILY_HINT_DISMISS_KEY) === "1";
  } catch {
    return false;
  }
}

export function FamilyFolderHint({
  familyWith,
}: {
  familyWith: readonly string[];
}): JSX.Element | null {
  const { client, user } = useAuth();
  const [hidden, setHidden] = useState<boolean>(dismissed);
  // Asked for only when the rest already holds: a member may not read it.
  const wanted = user?.role === "admin" && familyWith.length > 0 && !hidden;
  const q = useQuery({
    queryKey: FAMILY_FOLDER_QUERY_KEY,
    queryFn: () => fetchFamilyFolder(client),
    enabled: wanted,
    retry: false,
  });
  if (!wanted || !q.data?.choice_pending || q.data.candidates.length === 0) return null;
  return (
    <Alert role="note" className="mb-4" data-testid="family-folder-hint">
      <AlertDescription className="text-pretty [&_p:not(:last-child)]:mb-0">
        <p className="m-0">
          <strong>Share a folder with the family.</strong> Your library folder is private today. You
          can choose a folder in it that everyone can ask about.
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <Link
            to="/settings/family-folder"
            className="text-accent-text underline underline-offset-2"
          >
            Choose folder
          </Link>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="pointer-coarse:min-h-[44px]"
            onClick={() => {
              try {
                localStorage.setItem(FAMILY_HINT_DISMISS_KEY, "1");
              } catch {
                /* storage blocked: hide for this page view only */
              }
              setHidden(true);
            }}
          >
            Not now
          </Button>
        </div>
      </AlertDescription>
    </Alert>
  );
}
