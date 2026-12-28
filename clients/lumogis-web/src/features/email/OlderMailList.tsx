// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — the ticked list of older mail, after a move and (LUM-1145) after saving a
// rule. No older mail moves without it.
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";

import type { LikeMail } from "../../api/emailMoves";
import { formatDateTime } from "../../util/formatTimestamp";
import { mails as countMails } from "./moveWords";

export function OlderMailList({
  heading,
  mails,
  left,
  onLeftChange,
  showFrom,
  more,
  checked,
  folder,
  busy,
  onMove,
  onNotNow,
}: {
  heading: string;
  mails: LikeMail[];
  /** The mails unticked. */
  left: ReadonlySet<string>;
  onLeftChange: (next: ReadonlySet<string>) => void;
  showFrom: boolean;
  more: boolean;
  checked: boolean;
  folder: string | null;
  busy: boolean;
  onMove: (ids: string[]) => void;
  onNotNow: () => void;
}): JSX.Element {
  const ticked = mails.filter((m) => !left.has(m.signal_id));
  const filed = ticked.filter((m) => m.files).length;
  const folderText =
    filed === 0 || !folder
      ? null
      : filed === ticked.length
        ? `${filed === 1 ? "It leaves" : "They leave"} your inbox for the folder ${folder}.`
        : `${filed} of them ${filed === 1 ? "leaves" : "leave"} your inbox for the folder ${folder}.`;
  return (
    <>
      <p className="m-0 font-medium">{heading}</p>
      <ul
        role="list"
        className="m-0 flex max-h-72 list-none flex-col gap-2 overflow-y-auto p-0"
        data-testid="move-older-list"
      >
        {mails.map((m) => (
          <li key={m.signal_id}>
            <Label className="items-start">
              <Checkbox
                checked={!left.has(m.signal_id)}
                onCheckedChange={(on: boolean) => {
                  const next = new Set(left);
                  if (on) next.delete(m.signal_id);
                  else next.add(m.signal_id);
                  onLeftChange(next);
                }}
              />
              <span className="grid min-w-0 break-words">
                <span>{m.title}</span>
                <span className="text-xs text-muted-foreground">
                  {[
                    showFrom ? m.from_addr : "",
                    m.date ? formatDateTime(m.date, { withTime: false }) : "",
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </span>
            </Label>
          </li>
        ))}
      </ul>
      {more ? <p className="m-0">Showing the newest {mails.length}.</p> : null}
      {!checked ? (
        <p className="m-0">
          Lumogis couldn't reach your mailbox, so some of these may be gone from your inbox already.
        </p>
      ) : null}
      {folderText ? <p className="m-0">{folderText}</p> : null}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          size="sm"
          disabled={busy || ticked.length === 0}
          onClick={() => onMove(ticked.map((m) => m.signal_id))}
        >
          Move {countMails(ticked.length)}
        </Button>
        <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onNotNow}>
          Not now
        </Button>
      </div>
    </>
  );
}
