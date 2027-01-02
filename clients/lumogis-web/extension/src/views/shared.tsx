// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { useEffect, useRef, type JSX, type ReactNode } from "react";

/** A view's heading takes the focus, so the keyboard and a screen reader start at the top. */
export function ViewTitle({ children }: { children: ReactNode }): JSX.Element {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return (
    <h1 ref={ref} tabIndex={-1} className="m-0 text-lg font-bold outline-none">
      {children}
    </h1>
  );
}

export function Notice({ children, alert }: { children: ReactNode; alert?: boolean }): JSX.Element {
  return (
    <p role={alert ? "alert" : "status"} className="m-0 rounded-lg border border-border bg-muted p-3 text-sm">
      {children}
    </p>
  );
}
