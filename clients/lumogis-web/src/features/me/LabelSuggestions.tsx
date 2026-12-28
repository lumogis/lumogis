// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1145 — labels that seem to be missing. Nothing is made until Save.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";

import {
  getLabelSuggestions,
  olderMail,
  turnDownSuggestion,
  type LabelSuggestion,
} from "../../api/emailOwnWords";
import { PEOPLE_CATEGORY } from "../../api/emailSources";
import type { CategoryItem } from "../../api/meEmailLabels";
import { useAuth } from "../../auth/AuthProvider";
import { PageSection } from "../../components/page/PageSection";
import { formatDateTime } from "../../util/formatTimestamp";
import { mails } from "../email/moveWords";
import { reveal } from "../email/reveal";
import { OwnWordsList } from "./OwnWordsList";
import { suggestionDraft, type Draft } from "./sentences";

function line(s: LabelSuggestion): string {
  const names = s.senders.slice(0, 3);
  const from =
    names.length === 0
      ? ""
      : `, for example from ${names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`}`;
  return `${s.label}. ${mails(s.mails)}${from}.`;
}

/** The mail a suggestion was made from. */
function SuggestedMail({ suggestion }: { suggestion: LabelSuggestion }): JSX.Element {
  const { client } = useAuth();
  const q = useQuery({
    queryKey: ["email", "own-older", "suggestion", suggestion.key],
    // The list leaves out mail already in the place asked about. Suggested mail is
    // never in People itself, so asking about it lists all of it.
    queryFn: () => olderMail(client, { slug: PEOPLE_CATEGORY, key: suggestion.key }),
    retry: false,
  });
  if (q.isError) return <p className="m-0">Couldn't look for the mail.</p>;
  if (!q.data) {
    return (
      <p className="m-0 text-muted-foreground" role="status">
        Looking for the mail…
      </p>
    );
  }
  if (q.data.mails.length === 0) return <p className="m-0">None of it is in your inbox now.</p>;
  return (
    <ul
      role="list"
      aria-label={`Mail for ${suggestion.label}`}
      className="m-0 flex max-h-72 list-none flex-col gap-1 overflow-y-auto p-0"
    >
      {q.data.mails.map((m) => (
        <li key={m.signal_id} className="break-words [overflow-wrap:anywhere]">
          {m.title}
          <span className="block text-xs text-muted-foreground">
            {[m.from_addr, m.date ? formatDateTime(m.date, { withTime: false }) : ""]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </li>
      ))}
    </ul>
  );
}

export function LabelSuggestions({ items }: { items: CategoryItem[] }): JSX.Element | null {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [accepted, setAccepted] = useState<LabelSuggestion | null>(null);
  const [shown, setShown] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ["email-labels", "suggestions"],
    queryFn: () => getLabelSuggestions(client),
    retry: false,
  });
  const turnDownM = useMutation({
    mutationFn: (key: string) => turnDownSuggestion(client, key),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["email-labels", "suggestions"] }),
  });
  const suggestions = q.data?.suggestions ?? [];
  // After saving, the result stays although the suggestion is gone.
  if (suggestions.length === 0 && !accepted) return null;

  return (
    <PageSection title="Suggested labels">
      <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0 text-sm">
        {suggestions.map((s) =>
          drafts.length > 0 && accepted?.key === s.key ? null : (
            <li key={s.key} className="flex flex-col gap-2 py-2">
              <p className="m-0 break-words [overflow-wrap:anywhere]">{line(s)}</p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-expanded={shown === s.key}
                  aria-label={`${shown === s.key ? "Hide them" : "Show them"}: ${s.label}`}
                  onClick={() => setShown(shown === s.key ? null : s.key)}
                >
                  {shown === s.key ? "Hide them" : "Show them"}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  aria-label={`Add label: ${s.label}`}
                  onClick={() => {
                    setAccepted(s);
                    setDrafts([suggestionDraft(s)]);
                  }}
                >
                  Add label
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`No, thanks: ${s.label}`}
                  disabled={turnDownM.isPending}
                  onClick={() => turnDownM.mutate(s.key)}
                >
                  No, thanks
                </Button>
              </div>
              {shown === s.key ? <SuggestedMail suggestion={s} /> : null}
            </li>
          ),
        )}
      </ul>
      {turnDownM.isError ? (
        <p className="m-0 text-sm text-destructive" role="alert">
          Couldn't save that. Try again.
        </p>
      ) : null}
      {accepted ? (
        <div key={accepted.key} ref={reveal} tabIndex={-1}>
          <OwnWordsList
            drafts={drafts}
            setDrafts={setDrafts}
            items={items}
            fromLabel={accepted.from_label !== null}
            onCancel={() => {
              setDrafts([]);
              setAccepted(null);
            }}
          />
        </div>
      ) : null}
    </PageSection>
  );
}
