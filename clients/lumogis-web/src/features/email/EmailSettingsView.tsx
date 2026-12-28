// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Email (LUM-1061): one page in three sections — Mailboxes, Categories
// and labels, What matters to you. Sections, not tabs: tabs would hide two of the three
// on a phone. Each section has an id so an old address lands on it
// (`/me/email-labels` → `#labels`). Categories and What matters need a mailbox, so
// they show once one is connected.

import type { ReactNode } from "react";

import { useShellQuery } from "../../api/meShell";
import { MeEmailLabelsView } from "../me/MeEmailLabelsView";
import { MeRelevanceView } from "../me/MeRelevanceView";
import { useScrollToHash } from "../settings/useScrollToHash";
import { EmailSignalsView } from "../signals/EmailSignalsView";

const EMAIL_SECTIONS = [
  { id: "mailboxes", title: "Mailboxes" },
  { id: "labels", title: "Categories and labels" },
  { id: "what-matters", title: "What matters to you" },
] as const;

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }): JSX.Element {
  return (
    <section id={id} aria-labelledby={`${id}-heading`} className="flex scroll-mt-20 flex-col gap-2">
      <h2 id={`${id}-heading`} className="m-0 mt-2 text-lg font-semibold">
        {title}
      </h2>
      {children}
    </section>
  );
}

export function EmailSettingsView(): JSX.Element {
  const shell = useShellQuery();
  // If me/shell failed, show every section (each says so when it is empty) rather
  // than hide Labels and What matters from someone who has a mailbox.
  const connected = shell.state === "error" || (shell.state === "ready" && shell.flags.email_connected);
  useScrollToHash(shell.state !== "loading");
  const [mailboxes, labels, whatMatters] = EMAIL_SECTIONS;
  return (
    <div className="flex flex-col gap-4" data-testid="email-settings">
      <Section id={mailboxes.id} title={mailboxes.title}>
        <EmailSignalsView />
      </Section>
      {connected ? (
        <>
          <Section id={labels.id} title={labels.title}>
            <MeEmailLabelsView />
          </Section>
          <Section id={whatMatters.id} title={whatMatters.title}>
            <MeRelevanceView />
          </Section>
        </>
      ) : null}
    </div>
  );
}
