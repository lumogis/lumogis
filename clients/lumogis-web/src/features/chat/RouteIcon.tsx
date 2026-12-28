// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Where an answer was made (LUM-878): a house (on this computer) or a cloud (online), with a
// small warning mark when something Auto keeps on this computer (a filed email, a photo) went
// online because the person picked an online model. Icons only; the words are the label, and
// the model and the reason are in the answer's "More actions" menu.

import { Cloud, House, TriangleAlert } from "lucide-react";

import type { ChatRoute } from "../../api/chat";
import { routeIconLabel } from "./answerMeta";

export function RouteIcon({ route }: { route: Pick<ChatRoute, "path" | "kept_local_sent"> }): JSX.Element {
  const Icon = route.path === "local" ? House : Cloud;
  const label = routeIconLabel(route);
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className="inline-flex items-center gap-0.5 text-muted-foreground"
      data-testid="route-icon"
      data-path={route.path}
      data-warning={route.kept_local_sent ? "true" : "false"}
    >
      <Icon className="size-3" aria-hidden="true" />
      {route.kept_local_sent ? <TriangleAlert className="size-3 text-amber-600 dark:text-amber-500" aria-hidden="true" /> : null}
    </span>
  );
}
