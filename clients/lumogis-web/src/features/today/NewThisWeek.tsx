// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What Lumogis added to "What Lumogis knows" in the last seven days: one highlight, then the
// others. The dates are when Lumogis read something, so the words say "found", never when
// something happened. Names and titles are shown as plain text only.

import { ChevronRight } from "lucide-react";
import { Fragment, useState } from "react";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";

import type { EntityKind } from "../../api/search";
import type { NewEntries, NewEntry } from "../../api/today";
import { formatMentionDate } from "../entities/EntityMentions";
import { KIND_ORDER } from "../entities/kindLabels";
import { KindMark } from "../map/KindMark";
import { paramsForChoice } from "../map/mapModel";

/** Rows under the highlight before Show more. */
const ROWS_SHOWN = 5;

const KIND_WORDS: Record<EntityKind, [one: string, many: string]> = {
  person: ["person", "people"],
  org: ["organisation", "organisations"],
  project: ["project", "projects"],
  concept: ["idea", "ideas"],
  other: ["other", "others"],
};

function countLine({ total, counts }: NewEntries): string {
  const kinds = KIND_ORDER.flatMap((kind) => {
    const n = counts[kind] ?? 0;
    return n > 0 ? [`${n} ${KIND_WORDS[kind][n === 1 ? 0 : 1]}`] : [];
  });
  return `${total} new in the last 7 days: ${kinds.join(", ")}.`;
}

const onMap = (id: string) => `/map?${new URLSearchParams(paramsForChoice({ type: "entry", id }))}`;

/** "the document “Lease.pdf”", or "a chat" when the chat or note has no words to name it. */
function source({ source_kind, source_title }: NewEntry): string {
  return source_title ? `the ${source_kind} “${source_title}”` : `a ${source_kind}`;
}

// A link in a sentence: padded to 44 px, and no wider than the card, where the pointer is a finger.
const TEXT_LINK = "text-accent-text underline underline-offset-2 pointer-coarse:inline-block pointer-coarse:max-w-full pointer-coarse:py-3";

function Highlight({ entry, appearsWith }: { entry: NewEntry; appearsWith: NewEntries["appears_with"] }): JSX.Element {
  return (
    <div className="mb-2 flex gap-3 rounded-xl border border-accent-text/30 bg-accent-soft/40 p-4" data-testid="new-highlight">
      <span className="flex size-10 shrink-0 items-center justify-center rounded-full border border-border bg-card">
        <KindMark kind={entry.kind} />
      </span>
      <div className="min-w-0 flex-1 text-sm break-words">
        <Link className={`text-base font-semibold ${TEXT_LINK}`} to={onMap(entry.id)}>
          {entry.name}
        </Link>
        <p className="m-0 mt-1">
          First found in {source(entry)}, {formatMentionDate(entry.found_at)}
        </p>
        {entry.items > 1 ? <p className="m-0">In {entry.items} documents, chats or notes</p> : null}
        {appearsWith.length > 0 ? (
          <p className="m-0">
            Appears with{" "}
            {appearsWith.map((other, i) => (
              <Fragment key={other.id}>
                {i === 0 ? null : i === appearsWith.length - 1 ? " and " : ", "}
                <Link className={TEXT_LINK} to={onMap(other.id)}>
                  {other.name}
                </Link>
              </Fragment>
            ))}
          </p>
        ) : null}
      </div>
    </div>
  );
}

export function NewThisWeek({ data }: { data: NewEntries }): JSX.Element | null {
  const [all, setAll] = useState(false);
  const [first, ...rest] = data.entries;
  if (first === undefined) return null;
  const rows = all ? rest : rest.slice(0, ROWS_SHOWN);
  const hidden = rest.length - rows.length;
  const notSent = data.total - data.entries.length;
  return (
    <>
      <p className="m-0 mb-2 text-sm text-muted-foreground">{countLine(data)}</p>
      <Highlight entry={first} appearsWith={data.appears_with} />
      {rows.length > 0 ? (
        <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border overflow-hidden rounded-xl border border-border bg-card p-0">
          {rows.map((entry) => (
            <li key={entry.id}>
              <Link
                to={onMap(entry.id)}
                className="flex min-h-14 items-center gap-3 px-4 py-2.5 text-foreground no-underline outline-none hover:bg-muted hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring focus-visible:ring-inset"
              >
                <KindMark kind={entry.kind} />
                <span className="flex min-w-0 flex-1 flex-col break-words">
                  <span className="text-sm font-medium">{entry.name}</span>
                  <span className="text-xs text-muted-foreground">
                    In {source(entry)} · {formatMentionDate(entry.found_at)}
                  </span>
                </span>
                <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              </Link>
            </li>
          ))}
        </ul>
      ) : null}
      {hidden > 0 ? (
        <Button type="button" variant="outline" className="mt-2" onClick={() => setAll(true)}>
          Show more
        </Button>
      ) : notSent > 0 ? (
        <Link className="mt-2 inline-flex min-h-9 items-center text-sm text-accent-text underline underline-offset-2 pointer-coarse:min-h-[44px]" to="/map">
          and {notSent} more on the map
        </Link>
      ) : null}
    </>
  );
}
