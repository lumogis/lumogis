// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The line above an archived chat's transcript. A chat opened from search explains itself,
// and can be brought back where it is.

import { useEffect } from "react";

import { Button } from "@/components/ui/button";
import { notifyError } from "@/copy/feedback";

import type { ApiClient } from "../../api/client";
import { useChatRowActions } from "./useChatRowActions";

export function ArchivedChatLine({
  client,
  conversationId,
}: {
  client: ApiClient;
  conversationId: string;
}): JSX.Element {
  const { toggleArchive, archivePending, dialog, actionError, clearError } = useChatRowActions({ client });
  useEffect(() => {
    if (actionError === null) return;
    notifyError(actionError);
    clearError();
  }, [actionError, clearError]);

  return (
    <div
      className="flex flex-wrap items-center justify-center gap-x-2 px-3 pb-1 text-xs text-muted-foreground"
      data-testid="chat-archived-line"
    >
      <span>This chat is archived. Writing in it brings it back.</span>
      <Button
        type="button"
        variant="link"
        size="xs"
        className="h-auto p-0 text-xs underline pointer-coarse:min-h-[44px]"
        disabled={archivePending}
        onClick={() => toggleArchive(conversationId, false)}
      >
        Bring back
      </Button>
      {dialog}
    </div>
  );
}
