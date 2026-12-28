// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-742 — moving between the two email routes.
//
// "Filed" is a section inside Attachments rather than a
// peer: a tab of its own would make the history look as important as the pending
// queue, and it is not — you look at pending often and at history only when
// something seems missing.
//
// The count is shown only when it is non-zero. A badge is the quietest
// notification there is and it should be earned; a permanent "0" on an opt-in
// filing queue is an attention tax that buys nothing. Discovery is the empty
// state's job (see `AttachmentActivationPanel`); the badge's job is recurrence.

import { useNavigate } from "react-router-dom";

import { SegmentedControl } from "../../components/SegmentedControl";

export interface EmailTabsProps {
  active: "triage" | "attachments" | "sorted";
  /** Pending attachments across every mailbox. Omit or pass 0 to hide it. */
  pendingCount?: number;
}

export function EmailTabs({ active, pendingCount = 0 }: EmailTabsProps): JSX.Element {
  const navigate = useNavigate();
  return (
    <SegmentedControl
      ariaLabel="Email views"
      value={active}
      onChange={(v) => navigate(v === "triage" ? "/email" : `/email/${v}`)}
      options={[
        { value: "triage", label: "Triage" },
        {
          value: "attachments",
          label: pendingCount > 0 ? `Attachments (${pendingCount})` : "Attachments",
        },
        { value: "sorted", label: "Recently sorted" },
      ]}
    />
  );
}
