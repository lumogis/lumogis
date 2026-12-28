// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The mails behind one line of a clean-up's proposal, with why each one is there.
import { useInfiniteQuery } from "@tanstack/react-query";
import { useAuth } from "../../auth/AuthProvider";
import { Button } from "@/components/ui/button";
import { getCleanupItems, type CleanupItem } from "../../api/emailSources";
import { ruleSentence } from "../email/ruleSentence";

export interface CleanupItemsProps {
  sourceId: string;
  jobId: string;
  category: string;
  /** The category's label, as the line shows it. */
  name: string;
}

function reasonWords(item: CleanupItem, name: string): string | null {
  switch (item.reason) {
    case "rule":
      return item.rule ? `Your rule: ${ruleSentence(item.rule.match, name)}` : "One of your rules";
    case "known":
      return "From someone you know";
    case "pattern":
      return "Recognised by its sender or subject";
    case "model":
      return "Sorted by the AI";
    case "earlier":
      return "Kept from before";
    case "moved":
      return "You moved it here";
    case "none":
      return "No label fits";
    default:
      return null;
  }
}

export function CleanupItems({ sourceId, jobId, category, name }: CleanupItemsProps): JSX.Element {
  const { client } = useAuth();
  const q = useInfiniteQuery({
    queryKey: ["email-cleanup-items", sourceId, jobId, category],
    queryFn: ({ pageParam }) => getCleanupItems(client, sourceId, jobId, category, pageParam),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const shown = pages.reduce((n, page) => n + page.items.length, 0);
      return last.items.length > 0 && shown < last.total ? shown : undefined;
    },
  });
  const items = q.data?.pages.flatMap((page) => page.items) ?? [];

  if (q.isPending) return <p className="m-0 text-sm text-muted-foreground">Loading…</p>;
  return (
    <div className="grid gap-2">
      <ul data-testid="cleanup-items" className="m-0 grid list-none gap-2 p-0 text-sm">
        {items.map((item) => {
          const reason = reasonWords(item, name);
          return (
            <li key={item.signal_id} className="grid min-w-0 break-words border-l-2 pl-3">
              <span>{item.from_display || item.from_addr}</span>
              <span>{item.title}</span>
              {reason && <span className="text-muted-foreground">{reason}</span>}
            </li>
          );
        })}
      </ul>
      {q.isError && (
        <p role="alert" className="m-0 text-sm text-muted-foreground">
          Could not load the mails.
        </p>
      )}
      {q.hasNextPage && (
        <div>
          <Button
            type="button"
            variant="outline"
            onClick={() => void q.fetchNextPage()}
            disabled={q.isFetchingNextPage}
          >
            Show more
          </Button>
        </div>
      )}
    </div>
  );
}
