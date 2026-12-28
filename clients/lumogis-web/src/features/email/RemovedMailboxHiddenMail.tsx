// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The way back for hidden mail whose mailbox was removed: its hide rules went with
// the mailbox, so there is no "Stop hiding" button left anywhere else.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { ErrorAlert } from "@/components/page/ErrorAlert";
import { PageSection } from "@/components/page/PageSection";
import { Button } from "@/components/ui/button";
import { notifyDone } from "@/copy/feedback";

import type { ApiClient } from "../../api/client";
import { HIDDEN_MAIL_KEY, messageCount, showHiddenMail, type HiddenMailbox } from "../../api/hiddenMail";
import { describeError } from "../../copy/errors";

export function RemovedMailboxHiddenMail({
  client,
  mailboxes,
}: {
  client: ApiClient;
  mailboxes: HiddenMailbox[];
}): JSX.Element | null {
  const qc = useQueryClient();
  const showM = useMutation({
    mutationFn: (sourceId: string) => showHiddenMail(client, sourceId),
    onSuccess: () => notifyDone("That mail is no longer hidden."),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: HIDDEN_MAIL_KEY });
      void qc.invalidateQueries({ queryKey: ["email", "signals"] });
    },
  });
  if (mailboxes.length === 0) return null;
  return (
    <PageSection
      title="Hidden mail from removed mailboxes"
      description={
        <>
          From senders you hid. Only search on the{" "}
          <Link to="/email" className="text-accent-text underline underline-offset-2">
            Email page
          </Link>{" "}
          shows it.
        </>
      }
    >
      <ErrorAlert
        error={showM.isError ? describeError(showM.error, { action: "show that mail again" }) : null}
        className="mb-3"
      />
      <ul className="m-0 grid list-none gap-1 p-0">
        {mailboxes.map((m) => {
          const name = m.name || "A removed mailbox";
          return (
            <li
              key={m.source_id}
              className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b py-2 text-sm last:border-b-0"
            >
              <span className="min-w-0 flex-1 basis-40 break-words font-medium">{name}</span>
              <span className="text-muted-foreground">{messageCount(m.count)}</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                aria-label={`Show again ${name}`}
                disabled={showM.isPending}
                onClick={() => showM.mutate(m.source_id)}
              >
                Show again
              </Button>
            </li>
          );
        })}
      </ul>
    </PageSection>
  );
}
