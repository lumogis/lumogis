// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Admin household-sharing governance (LUM-584): review every item shared with
// the household and retract one on a member's behalf (retract-only, audited).
// Distinct from the owner-only unshare each member has on their own items —
// this is admin governance, server-gated by require_admin.
// Rebuilt on the shared components in LUM-993 plan B Pass 6.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { notifyDone } from "@/copy/feedback";

import {
  adminUnshare,
  fetchAdminSharedItems,
  transferKeptItem,
  type AdminSharedItem,
} from "../../api/adminSharedItems";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { EmptyState } from "../../components/page/EmptyState";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { RowActions } from "../../components/page/RowActions";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../components/ui/alert-dialog";
import { Button } from "../../components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../../components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { describeError, type DescribedError } from "../../copy/errors";
import { UserPicker } from "../_shared/UserPicker";

const RESOURCE_LABELS: Record<AdminSharedItem["resource_type"], string> = {
  notes: "note",
  audio_memos: "audio memo",
  sessions: "session",
  files: "document",
  entities: "entity",
  signals: "signal",
  projects: "project",
};

function rowKey(item: AdminSharedItem): string {
  return `${item.resource_type}:${item.resource_id}`;
}

function deleteConsequence(item: AdminSharedItem): string {
  if (item.resource_type === "projects") {
    return "The project goes away for everyone. Members keep the chats they had in it. This cannot be undone.";
  }
  return "The member who shared this is gone and there is no other copy. This cannot be undone.";
}

function ownerLabel(item: AdminSharedItem): string {
  if (item.owner_deleted) return "a former member";
  return item.source_owner_id ?? "another member";
}

export function AdminSharedItemsView(): JSX.Element | null {
  const { client } = useAuth();
  const user = useUser();
  const qc = useQueryClient();
  const [err, setErr] = useState<DescribedError | null>(null);
  const [confirming, setConfirming] = useState<AdminSharedItem | null>(null);

  const [giving, setGiving] = useState<AdminSharedItem | null>(null);
  const [newOwner, setNewOwner] = useState("");
  const [giveErr, setGiveErr] = useState<DescribedError | null>(null);

  const isAdmin = user?.role === "admin";

  const listQ = useQuery({
    queryKey: ["admin", "shared-items"],
    queryFn: () => fetchAdminSharedItems(client),
    enabled: isAdmin,
  });

  const unshareM = useMutation({
    mutationFn: (item: AdminSharedItem) =>
      adminUnshare(client, item.resource_type, item.resource_id),
    onSuccess: (_data, item) => {
      notifyDone(item.owner_deleted ? "Deleted." : "Stopped sharing.");
      void qc.invalidateQueries({ queryKey: ["admin", "shared-items"] });
    },
    // The routes return governance failures as `detail: { error, message }` with a
    // sentence written for the admin ("Couldn't fully unshare, please retry"), so
    // this is one of the two views that trusts the server's message.
    onError: (e) => {
      setErr(describeError(e, { trustServerMessage: true, action: "stop sharing that item" }));
      // The item may have changed since the list was loaded (its member deleted).
      void qc.invalidateQueries({ queryKey: ["admin", "shared-items"] });
    },
  });

  const giveM = useMutation({
    mutationFn: (v: { item: AdminSharedItem; to: string }) => transferKeptItem(client, v.item, v.to),
    onSuccess: () => {
      notifyDone("They own it now, and it is still shared.");
      setGiving(null);
      void qc.invalidateQueries({ queryKey: ["admin", "shared-items"] });
    },
    onError: (e) => setGiveErr(describeError(e, { trustServerMessage: true, action: "give that item to someone" })),
  });

  // Defense-in-depth: the /admin route already gates the whole subtree, but the
  // retract affordance must never render for a non-admin (mirrors the server
  // gate). Placed after the hooks so hook order stays stable.
  if (user && !isAdmin) return null;

  const items = listQ.data?.items ?? [];

  return (
    <section data-testid="admin-shared-items">
      <p className="mb-4 text-sm text-muted-foreground">
        Everything members have shared with the household. As an admin you can
        stop a share on a member&apos;s behalf. This removes the household
        copy only; the owner keeps their private original and can share it again.
        Items of a former member have no original: you can delete those for good, or
        give most of them to another member.
      </p>

      <ErrorAlert error={err} className="mb-4" />

      {listQ.isPending && (
        <LoadingPlaceholder label="Loading shared items…">
          <SkeletonText lines={4} />
        </LoadingPlaceholder>
      )}
      {listQ.isError && (
        <ErrorState message="Lumogis couldn't load the shared items." onRetry={() => void listQ.refetch()} />
      )}
      {listQ.isSuccess && items.length === 0 && (
        <EmptyState
          title="Nothing shared yet"
          helperText="Nothing is shared with the household yet. When a member shares something it will appear here."
        />
      )}

      {listQ.isSuccess && items.length > 0 && (
        <PageSection title="Shared with the household">
          <Table>
            <TableHeader className="max-sm:hidden">
              <TableRow>
                <TableHead>Item</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Shared by</TableHead>
                <TableHead className="w-12">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((item) => {
                const key = rowKey(item);
                const type = RESOURCE_LABELS[item.resource_type];
                const name = item.label ?? item.resource_id;
                return (
                  <TableRow key={key} data-testid={`shared-row-${key}`} className="max-sm:flex max-sm:flex-wrap max-sm:items-center">
                    <TableCell className="whitespace-normal break-words max-sm:w-full max-sm:font-medium sm:max-w-64">
                      {name}
                      {item.owner_deleted && item.resource_type === "files" && !item.can_transfer && (
                        <p className="text-sm font-normal text-muted-foreground">
                          This document follows its file in a library folder, so it can&apos;t be given to
                          someone. Change or delete the file there.
                        </p>
                      )}
                    </TableCell>
                    <TableCell className="capitalize text-muted-foreground">{type}</TableCell>
                    <TableCell className="text-muted-foreground max-sm:flex-1">{ownerLabel(item)}</TableCell>
                    <TableCell className="text-right">
                      <RowActions
                        label={`More actions for ${name}`}
                        items={[
                          ...(item.can_transfer
                            ? [
                                {
                                  label: "Give to someone…",
                                  onSelect: () => {
                                    setGiveErr(null);
                                    setNewOwner("");
                                    setGiving(item);
                                  },
                                },
                              ]
                            : []),
                          {
                            label: item.owner_deleted ? "Delete" : "Stop sharing",
                            destructive: true,
                            onSelect: () => {
                              setErr(null);
                              setConfirming(item);
                            },
                          },
                        ]}
                      />
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </PageSection>
      )}

      <AlertDialog open={confirming !== null} onOpenChange={(open) => (open ? undefined : setConfirming(null))}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {confirming
                ? `${confirming.owner_deleted ? "Delete" : "Stop sharing"} ${ownerLabel(confirming)}'s ${RESOURCE_LABELS[confirming.resource_type]}?`
                : "Stop sharing?"}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {confirming?.owner_deleted
                ? deleteConsequence(confirming)
                : "The household copy goes away. The owner keeps their private original and can share it again."}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructiveSolid"
              onClick={() => {
                if (confirming) unshareM.mutate(confirming);
                setConfirming(null);
              }}
            >
              {confirming?.owner_deleted ? "Delete" : "Stop sharing"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <Dialog
        open={giving !== null}
        onOpenChange={(open) => {
          if (!open && !giveM.isPending) setGiving(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Give this {giving ? RESOURCE_LABELS[giving.resource_type] : "item"} to someone</DialogTitle>
            <DialogDescription>
              They become its owner: they can edit it, delete it or stop sharing it. Until then the
              household keeps seeing it.
            </DialogDescription>
          </DialogHeader>
          <UserPicker value={newOwner} onChange={setNewOwner} isAdmin={isAdmin} />
          <ErrorAlert error={giveErr} />
          <DialogFooter>
            <Button type="button" variant="outline" disabled={giveM.isPending} onClick={() => setGiving(null)}>
              Cancel
            </Button>
            <Button
              type="button"
              disabled={newOwner === "" || giveM.isPending}
              onClick={() => {
                setGiveErr(null);
                if (giving) giveM.mutate({ item: giving, to: newOwner });
              }}
            >
              {giveM.isPending ? "Giving…" : "Give"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
