// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import type { EmailSignalRow } from "../../api/emailSources";

/** Who a reply goes to: the mail's Reply-To, else its sender. "" when unknown. */
export function replyAddress(signal: Pick<EmailSignalRow, "from_addr" | "reply_to">): string {
  return signal.reply_to?.length ? signal.reply_to.join(", ") : (signal.from_addr ?? "").trim();
}
