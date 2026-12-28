// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The five member-facing kinds of entry, in the order every screen lists them
// (LUM-196): the entry list's tabs, Connections' groups and the map's legend.

import type { EntityKind } from "../../api/search";

export const KIND_ORDER: readonly EntityKind[] = ["person", "org", "project", "concept", "other"];

export const KIND_LABELS: Record<EntityKind, string> = {
  person: "People",
  org: "Organisations",
  project: "Projects",
  concept: "Concepts",
  other: "Other",
};
