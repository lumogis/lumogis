// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1018 — one quiet line under the composer while the member's personal instructions
// are on and not empty, with a link to change them. A loading or failed read shows nothing:
// the hint must never claim they are on when it does not know. The strings live here, as
// for the privacy hint, not in help.ts (this is not (i) help).

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { MEMBER_INSTRUCTIONS_QUERY_KEY, fetchMemberInstructions } from "../../api/memberInstructions";
import { useAuth } from "../../auth/AuthProvider";

const HINT_TEXT = "Your personal instructions are on.";
const HINT_LINK = "Change";

/**
 * Where to change them, or null unless a successful read says something is sent. The answer
 * style lives on its own page; About you and facts on the other (LUM-1222).
 */
function useMemberInstructionsPage(): string | null {
  const { client } = useAuth();
  const q = useQuery({
    queryKey: MEMBER_INSTRUCTIONS_QUERY_KEY,
    queryFn: () => fetchMemberInstructions(client),
    staleTime: 5 * 60_000,
  });
  if (!q.isSuccess || !q.data.active) return null;
  return q.data.enabled && q.data.answer_style.trim() !== "" ? "/settings/instructions" : "/settings/facts";
}

export function PersonalInstructionsHint(): JSX.Element | null {
  const page = useMemberInstructionsPage();
  if (page === null) return null;
  return (
    <p
      className="m-0 text-center text-xs text-muted-foreground"
      data-testid="personal-instructions-hint"
    >
      {HINT_TEXT}{" "}
      <Link to={page} className="text-accent-text underline underline-offset-2">
        {HINT_LINK}
      </Link>
    </p>
  );
}
