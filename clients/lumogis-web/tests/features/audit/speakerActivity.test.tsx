// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { AuditEntry } from "../../../src/api/audit";
import { auditSentence } from "../../../src/features/audit/_shared/auditWords";
import { AuditFilters } from "../../../src/features/audit/AuditFilters";
import { auditEntrySummary } from "../../../src/util/auditSummary";

function row(result: unknown, input: unknown = { action: "dimmer", speaker: "Office" }): AuditEntry {
  return {
    action_name: "speaker_device_switched",
    event_type: "house.speaker.switched",
    description: "speaker_device_switched via homeassistant",
    input_summary: typeof input === "string" ? input : JSON.stringify(input),
    result_summary: typeof result === "string" ? result : JSON.stringify(result),
  } as AuditEntry;
}

const lamp = { id: "light.desk", name: "Desk lamp", result: "done", change: "brightness to 50 percent" };

describe("a speaker's Activity row", () => {
  it("says that a speaker switched something", () => {
    expect(auditSentence(row({ devices: [] }))).toBe("A speaker switched something");
    expect(auditSentence({ action_name: "", event_type: "house.speaker.switched" })).toBe(
      "A speaker switched something",
    );
  });

  it("names the speaker, the devices, the change and the approval", () => {
    const devices = [
      lamp,
      { ...lamp, id: "light.ceiling", name: "Ceiling light" },
      { id: "switch.relay", name: "Front relay", result: "left_out", change: null },
    ];
    expect(auditEntrySummary(row({ devices, approved: true }))).toBe(
      "Office speaker: Desk lamp, Ceiling light: brightness to 50 percent. " +
        "Front relay: left alone. Approved on a phone.",
    );
  });

  it("says what failed or is unsure without claiming the change", () => {
    const devices = [
      { ...lamp, result: "failed" },
      { ...lamp, name: "Fan", result: "unsure" },
      { ...lamp, name: "Heater", change: null },
    ];
    expect(auditEntrySummary(row({ devices, approved: false }, { speaker: "Kitchen speaker" }))).toBe(
      "Kitchen speaker: Desk lamp: didn't work. Fan: not sure it worked. Heater: switched.",
    );
  });

  it.each([
    ["broken JSON", "{not json}"],
    ["no devices", { approved: true }],
    ["an empty list", { devices: [] }],
    ["an unknown result", { devices: [{ ...lamp, result: "melted" }] }],
  ])("falls back to the usual summary on %s", (_what, result) => {
    expect(auditEntrySummary(row(result))).toBe("speaker_device_switched via homeassistant");
  });
});

describe("the Speakers filter", () => {
  it("asks for the speaker events", () => {
    const onEventTypeChange = vi.fn();
    render(
      <AuditFilters scope="member" liveEnabled={false} onLiveChange={() => {}} onEventTypeChange={onEventTypeChange} />,
    );
    fireEvent.click(screen.getByText("Speakers"));
    expect(onEventTypeChange).toHaveBeenCalledWith("house.speaker");
  });
});
