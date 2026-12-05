// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Knowledge graph for everyone (LUM-1061). Admins get the page with
// Turn on / Turn off; members get one read-only line driven by the shell flag
// (a member can open the address while the graph is off, so the line must not
// claim it is on).

import { useShellState } from "../../api/meShell";
import { useUser } from "../../auth/AuthProvider";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { AdminKnowledgeGraphView } from "../admin/AdminKnowledgeGraphView";

export const KG_MEMBER_ON =
  "The knowledge graph is on. It links people, places and things across your documents. Your household admin turns it on or off.";
export const KG_MEMBER_OFF = "The knowledge graph is off. Your household admin can turn it on.";

function MemberKnowledgeGraph(): JSX.Element {
  const shell = useShellState();
  if (shell === undefined) {
    return (
      <LoadingPlaceholder label="Loading…">
        <SkeletonText lines={2} />
      </LoadingPlaceholder>
    );
  }
  return (
    <PageSection title="Knowledge graph">
      <p className="m-0 text-sm">{shell.knowledge_graph_on ? KG_MEMBER_ON : KG_MEMBER_OFF}</p>
    </PageSection>
  );
}

export function KnowledgeGraphPage(): JSX.Element {
  const user = useUser();
  return user?.role === "admin" ? <AdminKnowledgeGraphView /> : <MemberKnowledgeGraph />;
}
