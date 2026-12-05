// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Inline error beside the form that caused it (LUM-1016): one plain sentence,
// plus the raw details for admins. Replaces the hand-made destructive Alerts.

import { Alert, AlertDescription } from "@/components/ui/alert";
import type { DescribedError } from "@/copy/errors";

import { ErrorDetails } from "./ErrorDetails";

export function ErrorAlert({
  error: described,
  className,
}: {
  error: DescribedError | null;
  className?: string;
}): JSX.Element | null {
  if (!described) return null;
  return (
    <Alert variant="destructive" role="alert" className={className}>
      <AlertDescription>{described.message}</AlertDescription>
      <ErrorDetails details={described.details} />
    </Alert>
  );
}
