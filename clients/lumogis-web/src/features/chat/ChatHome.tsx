// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The chat column's bottom part, in BOTH states (LUM-1047 fix pass, E1; ADR 301 as amended by
// the LUM-1035 ADR).
//
// Empty (LUM-993 Pass 2b): a heading, the composer, then the empty-region content. LUM-993
// Decision 8 as amended by LUM-1009 D15: chips always, plus the library note when the library is
// empty (chips first). The "Chats are saved" line sits under the composer until the first message
// is sent on this device (LUM-1047), so the heading's (i) also carries it for good. On a wide
// screen the block is centred; on a phone (`max-[720px]:`) the composer sits at the bottom, where
// it stays after the first message, with the heading and the suggestions above it. Only the
// visual order changes: the DOM order (heading, composer, suggestions) and so the keyboard and
// screen-reader order are the same at every width.
//
// Not empty: the send error, the long-chat notice, the composer and its footer, docked under the
// transcript.
//
// One mount: the composer sits in the same slot in both states, so the first send keeps its DOM
// node and its focus, and the phone keyboard stays up. Anything that must sit next to the
// composer goes into a slot here, never into a second tree beside it, or the first send
// remounts the composer again.
//
// `max-[720px]:` is `@media (width < 720px)`, the complement of the shell's
// `@container shell (min-width: 720px)` (tokens.css). The shell is `position: fixed; inset: 0`,
// so its width is the viewport's and the two agree; change both together.

import type { ReactNode } from "react";

import { InfoTip } from "../../components/page/InfoTip";
import { help } from "../../copy/help";
import { pageDocs } from "../../copy/helpDocs";

export const CHAT_HOME_HEADING = "What can I help you with?";

export interface ChatHomeProps {
  /** The thread is empty: heading and suggestions show, centred on a wide screen. */
  empty: boolean;
  /** Above the composer when not empty: the send error and the long-chat notice. */
  above?: ReactNode;
  /** The composer, or null (read-only chat). */
  composer: ReactNode;
  /** Under the composer when empty: the send error (today's empty-state order). */
  after?: ReactNode;
  /** Under the composer in both states: hints, saved-chats note, keyboard hints. */
  footer: ReactNode;
  /** Empty only: the suggestion chips and the library note. */
  below?: ReactNode;
}

// Tailwind finds a class only as a COMPLETE token in the source: every class is written out in full.
const DOCK_CLASSES = "mx-auto flex w-full max-w-(--lumogis-page-w) flex-col gap-2 pt-2";
// The phone root keeps `px-1`: `overflow-y: auto` makes `overflow-x` auto too, and without the
// inset the composer's shadow would be clipped at the sides.
const HOME_CLASSES =
  "mx-auto flex w-full max-w-(--lumogis-page-w) flex-1 flex-col justify-center gap-6 px-1 py-8 max-[720px]:min-h-0 max-[720px]:justify-start max-[720px]:gap-4 max-[720px]:overflow-y-auto max-[720px]:pt-4 max-[720px]:pb-0";
const HEADING_ROW = "flex items-center justify-center gap-1 max-[720px]:order-1 max-[720px]:my-auto";
const COMPOSER_BLOCK_EMPTY =
  "flex flex-col gap-2 max-[720px]:order-3 max-[720px]:sticky max-[720px]:bottom-0 max-[720px]:bg-background";
const COMPOSER_BLOCK_DOCKED = "flex flex-col gap-2";
const BELOW = "flex flex-col gap-4 max-[720px]:order-2";

export function ChatHome({ empty, above, composer, after, footer, below }: ChatHomeProps): JSX.Element {
  // Every slot is always an expression (null when unused), so React keeps the composer's position.
  return (
    <div className={empty ? HOME_CLASSES : DOCK_CLASSES} data-testid={empty ? "chat-home" : undefined}>
      {empty ? (
        <div className={HEADING_ROW}>
          <h1 className="m-0 text-center text-2xl font-semibold tracking-tight md:text-3xl">{CHAT_HOME_HEADING}</h1>
          <InfoTip about="chat" docs={pageDocs("chat")}>
            {help.chat.about}
            <span className="mt-2 block">
              {help.chat.history} {help.chat.historyAbout}
            </span>
          </InfoTip>
        </div>
      ) : null}
      <div className={empty ? COMPOSER_BLOCK_EMPTY : COMPOSER_BLOCK_DOCKED}>
        {above ?? null}
        {composer}
        {after ?? null}
        {footer}
      </div>
      {empty && below ? <div className={BELOW}>{below}</div> : null}
    </div>
  );
}
