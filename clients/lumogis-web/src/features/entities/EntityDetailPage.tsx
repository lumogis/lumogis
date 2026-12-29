// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Entry page (LUM-160/LUM-161): the entity card (with the owner-only "Edit
// names" dialog and, from LUM-966, Delete), "Connections" (LUM-196: the entries that
// appear with this one, with a map on request), a "Mentioned in" section listing what the
// viewer can open, and the owner-only History of merges with Undo (LUM-965). After a split
// (LUM-968) a line above the card names the new entry; it lives here, not in the card,
// because a refresh remounts the card.

import { PageHeader } from "../../components/page/PageHeader";
import { help } from "../../copy/help";
import { pageDocs } from "../../copy/helpDocs";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { useAuth } from "../../auth/AuthProvider";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { EntityCardPanel } from "../memory/EntityCard";
import { EntityConnections } from "./EntityConnections";
import { EntityHistory } from "./EntityHistory";
import { EntityMentions } from "./EntityMentions";

export function EntityDetailPage(): JSX.Element {
  const { entityId } = useParams<{ entityId: string }>();
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [isOwner, setIsOwner] = useState(true);
  const [name, setName] = useState<string | null>(null);
  // History is owner-only: wait for the card so a non-owner never asks for it (403).
  const [cardLoaded, setCardLoaded] = useState(false);
  // Bumped after an undo or a move so the card re-fetches (the survivor's names changed).
  const [cardKey, setCardKey] = useState(0);
  // LUM-968: what the last split made. Outside the keyed card, which remounts on refresh.
  const [splitOff, setSplitOff] = useState<{ id: string; name: string; searchReady: boolean } | null>(
    null,
  );
  useEffect(() => {
    setSplitOff(null);
    // Following a connection reuses this page for another entry: forget the last one's
    // name and owner flag until its card loads (LUM-196).
    setName(null);
    setIsOwner(true);
    setCardLoaded(false);
  }, [entityId]);
  const refreshAll = (): void => {
    void queryClient.invalidateQueries({ queryKey: ["kg", "entities"] });
    setCardKey((k) => k + 1);
  };

  if (!entityId) {
    return (
      <Alert variant="destructive">
        <AlertDescription>This link is missing the entry it points to.</AlertDescription>
      </Alert>
    );
  }

  return (
    <section data-testid="entity-detail-page">
      <p className="mb-2">
        <Link to="/entities" className="text-accent-text underline underline-offset-2">
          ← What Lumogis knows
        </Link>
      </p>
      <PageHeader title={name ?? "Entry"} info={help.entities.about} docs={pageDocs("entities")} />
      <p className="mt-0 mb-4">
        <Link to={`/map?entry=${encodeURIComponent(entityId)}`} className="text-accent-text underline underline-offset-2">
          Show on the map
        </Link>
      </p>
      {splitOff !== null && (
        <Alert className="mb-3" data-testid="entity-split-done">
          <AlertDescription>
            Split off “{splitOff.name}”.{" "}
            <Link
              to={`/entities/${encodeURIComponent(splitOff.id)}`}
              className="text-accent-text underline underline-offset-2"
            >
              Open the new entry
            </Link>
            {!splitOff.searchReady &&
              " Search by meaning will find it after you next change its names."}
          </AlertDescription>
        </Alert>
      )}
      {/* The entry is part of the keys: an open dialog or undo result must not stay when
          the browser history or a connection leads to another entry. */}
      <EntityCardPanel
        key={`${entityId}:${cardKey}`}
        entityId={entityId}
        client={client}
        allowEdit
        onCardLoaded={(c) => {
          setIsOwner(c.is_owner ?? true);
          setName(c.name);
          setCardLoaded(true);
        }}
        onEdited={refreshAll}
        onSplit={(res) =>
          setSplitOff({ id: res.new.entity_id, name: res.new.name, searchReady: res.search_ready })
        }
        onDeleted={(deleted) => {
          // The entry is gone: back to the list, which says what Lumogis won't learn.
          void queryClient.invalidateQueries({ queryKey: ["kg", "entities"] });
          navigate("/entities", { state: { deleted } });
        }}
      />
      <EntityConnections entityId={entityId} client={client} isOwner={isOwner} entryName={name ?? "This entry"} />
      <EntityMentions entityId={entityId} client={client} isOwner={isOwner} />
      <EntityHistory
        key={entityId}
        entityId={entityId}
        client={client}
        isOwner={cardLoaded && isOwner}
        onChanged={refreshAll}
      />
    </section>
  );
}
