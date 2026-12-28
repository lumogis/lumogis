// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Mail kept out of sight because its sender was hidden, per mailbox.
import type { ApiClient } from "./client";

export interface HiddenMailbox {
  source_id: string;
  /** Empty when Lumogis no longer knows what the mailbox was called. */
  name: string;
  count: number;
  /** The mailbox is gone, so there is no hide rule left to clear. */
  removed: boolean;
}

export const HIDDEN_MAIL_KEY = ["email", "hidden-mail"];

export function fetchHiddenMail(client: ApiClient): Promise<{ mailboxes: HiddenMailbox[] }> {
  return client.getJson("/api/v1/email/hidden-mail");
}

/** Only for a removed mailbox; the server answers 404 for one that still exists. */
export function showHiddenMail(client: ApiClient, sourceId: string): Promise<{ shown: number }> {
  return client.postJson("/api/v1/email/hidden-mail/show", { source_id: sourceId });
}

export function messageCount(n: number): string {
  return n === 1 ? "1 message" : `${n} messages`;
}
