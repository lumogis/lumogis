// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-196 — one line where the "Show as map" button would be when the knowledge
// graph is off: says the map is available with the graph on and who can turn it
// on. The admin is the one who turns it on, so they get a link instead of "ask
// your admin". Nothing while the shell state is still loading or failed.

import { Link } from "react-router-dom";

import { useUser } from "../auth/AuthProvider";
import { useShellState } from "../api/meShell";

export const GRAPH_OFF_MAP_HINT =
  "A map of these connections is available when the knowledge graph is on. Your household admin can turn it on.";
export const GRAPH_OFF_MAP_HINT_ADMIN =
  "A map of these connections is available when the knowledge graph is on.";

export function GraphOffHint(): JSX.Element | null {
  const shell = useShellState();
  const user = useUser();
  if (shell === undefined || shell.knowledge_graph_on) return null;

  const isAdmin = user?.role === "admin";
  return (
    <p data-testid="graph-off-hint" className="m-0 text-xs text-muted-foreground">
      {isAdmin ? GRAPH_OFF_MAP_HINT_ADMIN : GRAPH_OFF_MAP_HINT}
      {isAdmin && (
        <>
          {" "}
          <Link
            to="/settings/knowledge-graph"
            className="text-accent-text underline underline-offset-2"
          >
            Turn it on in Settings
          </Link>
        </>
      )}
    </p>
  );
}
