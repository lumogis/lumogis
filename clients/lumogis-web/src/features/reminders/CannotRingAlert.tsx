// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// No phone or browser of the member would ring (LUM-1143): on the page and in the chat card.

import { BellRing } from "lucide-react";
import { Link } from "react-router-dom";

import { Alert, AlertDescription } from "@/components/ui/alert";

export function CannotRingAlert({ className }: { className?: string }): JSX.Element {
  return (
    <Alert className={className}>
      <BellRing aria-hidden="true" />
      <AlertDescription>
        Reminders can&apos;t ring on your phone yet. <Link to="/settings/notifications">Turn on notifications</Link>
      </AlertDescription>
    </Alert>
  );
}
