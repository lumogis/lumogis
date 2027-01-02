// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Under an answer (LUM-1222): the facts it used, the member's own and those others shared.
// Core matches words, so the line says "from", never "only from".

import { Link } from "react-router-dom";

import type { UsedFact } from "../../api/facts";
import * as copy from "../../copy/facts";

export function FactsUsed({ facts }: { facts: readonly UsedFact[] }): JSX.Element | null {
  if (facts.length === 0) return null;
  const groups = new Map<string, string[]>();
  for (const f of facts) {
    const head = f.mine ? copy.USED_MINE : copy.usedShared(f.shared_by ?? copy.SOMEONE);
    groups.set(head, [...(groups.get(head) ?? []), f.text]);
  }
  return (
    <div className="flex flex-col gap-0.5 text-xs break-words text-muted-foreground" data-testid="facts-used">
      {[...groups].map(([head, texts]) => (
        <p key={head} className="m-0">
          {head} {texts.join(" ")}
        </p>
      ))}
      <Link
        to={copy.FACTS_PATH}
        className="w-fit underline underline-offset-2 pointer-coarse:inline-flex pointer-coarse:min-h-[44px] pointer-coarse:items-center"
      >
        {copy.FACTS_PAGE_TITLE}
      </Link>
    </div>
  );
}
