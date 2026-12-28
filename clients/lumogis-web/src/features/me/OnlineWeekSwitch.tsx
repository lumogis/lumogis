// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "This week so far" / "Last week" switch for the What went online page (LUM-1038). The week
// itself lives in the page address; see `useOnlineWeekParams`.

import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";

export function OnlineWeekSwitch({ week, onChange }: { week: 0 | 1; onChange: (next: 0 | 1) => void }): JSX.Element {
  return (
    <ToggleGroup
      variant="outline"
      aria-label="Which week to show"
      value={[String(week)]}
      onValueChange={(next: unknown[]) => {
        const picked = next[0];
        if (picked === "0") onChange(0);
        else if (picked === "1") onChange(1);
      }}
    >
      <ToggleGroupItem value="0">This week so far</ToggleGroupItem>
      <ToggleGroupItem value="1">Last week</ToggleGroupItem>
    </ToggleGroup>
  );
}
