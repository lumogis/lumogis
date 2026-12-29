// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The small shape that stands for a kind, as on the map: kinds differ by shape and colour.

import type { EntityKind } from "../../api/search";
import { KIND_SHAPES } from "./mapDraw";

// Written out so that Tailwind finds each class.
const KIND_FILL: Record<EntityKind, string> = {
  person: "fill-(--lumogis-map-person)",
  org: "fill-(--lumogis-map-org)",
  project: "fill-(--lumogis-map-project)",
  concept: "fill-(--lumogis-map-concept)",
  other: "fill-(--lumogis-map-other)",
};

export function KindMark({ kind }: { kind: EntityKind }): JSX.Element {
  const corners = KIND_SHAPES[kind];
  return (
    <svg viewBox="-1.3 -1.3 2.6 2.6" aria-hidden="true" className={`inline-block size-3 shrink-0 ${KIND_FILL[kind]}`}>
      {corners ? <polygon points={corners.map((c) => c.join(",")).join(" ")} /> : <circle r="1.1" />}
    </svg>
  );
}
