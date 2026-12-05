// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The raw text of an error, for whoever looks after Lumogis (LUM-1016). Renders
// nothing for members and outside the signed-in app: the aim is to keep server
// text off the page, not to hide it from anyone who could read it anyway.

import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Button } from "@/components/ui/button";
import { useCopyToClipboard } from "@/hooks/useCopyToClipboard";

import { useIsAdmin } from "./viewerRole";

export function ErrorDetails({ details }: { details: string | null | undefined }): JSX.Element | null {
  const isAdmin = useIsAdmin();
  const { copied, copy } = useCopyToClipboard();
  if (!isAdmin || !details) return null;
  const canCopy = typeof navigator !== "undefined" && navigator.clipboard !== undefined;
  return (
    <Collapsible className="w-full text-left" data-testid="error-details">
      <CollapsibleTrigger className="text-xs text-muted-foreground underline underline-offset-2">
        Details for whoever looks after Lumogis
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-2">
        <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-2 text-xs">
          {details}
        </pre>
        {canCopy ? (
          <Button type="button" variant="outline" size="sm" className="mt-2" onClick={() => void copy(details)}>
            {copied ? "Copied" : "Copy"}
          </Button>
        ) : null}
      </CollapsibleContent>
    </Collapsible>
  );
}
