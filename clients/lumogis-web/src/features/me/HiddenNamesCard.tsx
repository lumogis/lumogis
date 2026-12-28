// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Names to hide before a question goes online (LUM-1128): one list for the household, which
// every member may change. It means something only at "Online AI, cleaned", so it shows only
// there.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useRef, useState } from "react";

import { notifySaved } from "@/copy/feedback";

import { fetchHiddenNames, putHiddenNames } from "../../api/hiddenNames";
import { fetchMePrivacyMode } from "../../api/privacyMode";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";
import { describeError } from "../../copy/errors";

const TITLE = "Names to hide before a question goes online";
const QUERY_KEY = ["hidden-names"] as const;
const TOO_MANY = "Use at most 200 lines, each with at most 200 characters.";

export function HiddenNamesCard(): JSX.Element | null {
  const { client } = useAuth();
  const q = useQuery({ queryKey: ["me", "privacy-mode"], queryFn: () => fetchMePrivacyMode(client) });
  return q.data?.privacy_effective === "allow_cleaned" ? <HiddenNamesForm /> : null;
}

function HiddenNamesForm(): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const id = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const draftRef = useRef<string | null>(null);
  draftRef.current = draft;
  const q = useQuery({ queryKey: QUERY_KEY, queryFn: () => fetchHiddenNames(client) });
  const save = useMutation({
    mutationFn: (text: string) => putHiddenNames(client, text.split("\n")),
    onSuccess: (data, sent) => {
      queryClient.setQueryData(QUERY_KEY, data);
      // Text typed while the save was in flight stays in the box, still unsaved.
      if (draftRef.current === sent) {
        setDraft(null);
        notifySaved();
      }
    },
  });

  if (q.isLoading) {
    return (
      <PageSection title={TITLE}>
        <LoadingPlaceholder label="Loading the names…">
          <SkeletonText lines={2} />
        </LoadingPlaceholder>
      </PageSection>
    );
  }
  // A failed reload in the background keeps the box, with what was typed in it.
  if (q.isError && q.data === undefined) {
    return (
      <PageSection title={TITLE}>
        <ErrorState message="Lumogis couldn't load the names." onRetry={() => void q.refetch()} />
      </PageSection>
    );
  }

  const stored = (q.data?.names ?? []).join("\n");
  const text = draft ?? stored;
  return (
    <PageSection title={TITLE} description="One list for the whole household.">
      <p id={`${id}-help`} className="m-0 mb-2 text-sm text-muted-foreground">
        Lumogis already hides the names of members and of people it knows. Add others here, for example a child
        without an account. One person per line: the full name first, then nicknames after commas, such as Annika
        Meier, Annika, Anni. Names only: a name that is also a word, such as Rose, hides that word too.
      </p>
      <Textarea
        aria-label={TITLE}
        aria-describedby={`${id}-help`}
        value={text}
        onChange={(e) => {
          if (!save.isPending) save.reset();
          setDraft(e.target.value);
        }}
      />
      <Button
        type="button"
        className="mt-3"
        disabled={save.isPending || text === stored}
        onClick={() => save.mutate(text)}
      >
        Save
      </Button>
      <ErrorAlert
        error={save.isError ? describeError(save.error, { action: "save the names", statuses: { 422: TOO_MANY } }) : null}
        className="mt-3"
      />
    </PageSection>
  );
}
