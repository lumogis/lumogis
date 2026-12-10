// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The empty chat (LUM-993 Pass 2b): a heading and the composer, centred, then
// the empty-region content. LUM-993 Decision 8 as amended by LUM-1009 D15: chips
// always, plus the library card when the library is empty (chips first). The
// "Chats are saved" line sits under the composer until the first message is sent on this
// device (LUM-1047), so the heading's (i) also carries it for good.

import type { ReactNode } from "react";

import { InfoTip } from "../../components/page/InfoTip";
import { help } from "../../copy/help";
import { pageDocs } from "../../copy/helpDocs";

export const CHAT_HOME_HEADING = "What can I help you with?";

export interface ChatHomeProps {
  composer: ReactNode;
  /** Shown under the composer: the library card or the suggestion chips. */
  below?: ReactNode;
}

export function ChatHome({ composer, below }: ChatHomeProps): JSX.Element {
  return (
    <div className="mx-auto flex w-full max-w-(--lumogis-page-w) flex-1 flex-col justify-center gap-6 px-1 py-8" data-testid="chat-home">
      <div className="flex items-center justify-center gap-1">
        <h1 className="m-0 text-center text-2xl font-semibold tracking-tight md:text-3xl">{CHAT_HOME_HEADING}</h1>
        <InfoTip about="chat" docs={pageDocs("chat")}>
          {help.chat.about}
          <span className="mt-2 block">
            {help.chat.history} {help.chat.historyAbout}
          </span>
        </InfoTip>
      </div>
      {composer}
      {below ? <div className="flex flex-col gap-4">{below}</div> : null}
    </div>
  );
}
