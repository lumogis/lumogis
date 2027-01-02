// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Calendar: the member's calendars, adding one, and changing its link or login.
import { useState } from "react";

import type { SourceRow } from "../../api/sources";
import { AddCalendarPanel } from "./AddCalendarPanel";
import { SourcesView, type ManagedSourceType } from "./SourcesView";

const CALENDAR_TYPES: ReadonlyArray<ManagedSourceType> = ["caldav"];

export function CalendarView(): JSX.Element {
  const [changing, setChanging] = useState<SourceRow | null>(null);
  return (
    <SourcesView
      types={CALENDAR_TYPES}
      onChange={setChanging}
      addPanel={(added) => (
        // A form of its own for each, so that nothing typed moves from one to another.
        <AddCalendarPanel
          key={changing?.id ?? "add"}
          changing={changing ?? undefined}
          onCancel={() => setChanging(null)}
          onAdded={(message) => {
            setChanging(null);
            added(message);
          }}
        />
      )}
    />
  );
}
