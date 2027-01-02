// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import type { MessageStep, StepPicture } from "../../api/chat";

const MAX_PICTURES = 4;

/** One per event over all steps: people if any, else the rest; the newest four, oldest first. */
export function picturesOf(steps: MessageStep[]): StepPicture[] {
  const found = new Map<string, StepPicture>();
  for (const picture of steps.flatMap((s) => s.pictures ?? [])) {
    if (!found.has(picture.event_id)) found.set(picture.event_id, picture);
  }
  const all = [...found.values()];
  const people = all.filter((p) => p.person);
  return (people.length > 0 ? people : all).sort((a, b) => a.at - b.at).slice(-MAX_PICTURES);
}
