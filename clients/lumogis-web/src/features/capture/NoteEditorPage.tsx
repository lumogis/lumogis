// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The three editor routes (LUM-977 step 2b, P4): `/capture/new`, `/capture/device/:localId` (a note
// kept on this device) and `/capture/:captureId` (a note on the server). One page resolves the route
// to a note and renders one `NoteEditor` keyed by the engine's local id. The open editor survives
// its own URL changes: the page replaces the URL as the note moves on (new -> device -> server)
// without a remount, and a route change that names the open note neither remounts nor loads.

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";

import { ApiError } from "../../api/client";
import { describeCaptureError, getCapture, type CaptureDetail } from "../../api/captures";
import { useAuth } from "../../auth/AuthProvider";
import { EmptyState } from "../../components/page/EmptyState";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import {
  EMPTY_FIELDS,
  findRowForServerId,
  getDeviceNote,
  getMovedServerId,
  isRowClean,
  removeIfClean,
  type DeviceNote,
  type NoteFields,
  type RowIdentity,
} from "../../pwa/captureOutbox";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { randomUuid } from "../../util/uuid";
import { NoteEditor, NoteReadOnly, type EditorInit, type ReadOnlyNote } from "./NoteEditor";
import { noteOpenTimeoutMs } from "./noteEditorSupport";
import { applyDisplayRule } from "./noteSummary";
import { NOTES_LIST_KEY, noteDetailKey, removeNoteFromCaches } from "./useNotesList";

const UNREACHABLE_COPY = "Can't reach your server right now.";

type Route = { kind: "new" } | { kind: "server"; captureId: string } | { kind: "device"; localId: string };

type View =
  | { t: "loading" }
  | { t: "editor"; init: EditorInit; probeGone: boolean }
  | { t: "readonly"; note: ReadOnlyNote; notice: string; pendingNotice?: string; retry: boolean }
  | { t: "unavailable" }
  | { t: "deleted" }
  | { t: "device_gone" }
  | { t: "error"; message: string; details: string | null };

interface Session {
  localId: string;
  serverId?: string;
}

function serverFields(d: CaptureDetail): NoteFields {
  return { title: d.title ?? "", text: d.text ?? "", url: d.url ?? null, in_chat: d.in_chat, pinned: d.pinned ?? false };
}

function hasUnsentContent(row: DeviceNote | null): row is DeviceNote {
  return !!row && !isRowClean(row);
}

export function NoteEditorPage(): JSX.Element {
  const { client, user } = useAuth();
  const ownerId = user?.id ?? "";
  const qc = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const params = useParams();
  const online = useOnlineStatus();

  const route: Route = location.pathname === "/capture/new"
    ? { kind: "new" }
    : params.localId
      ? { kind: "device", localId: params.localId }
      : { kind: "server", captureId: params.captureId ?? "" };

  // The id of a note begun at /capture/new: from route state, or one made once (StrictMode-safe).
  const [freshLocalId] = useState(() => randomUuid());
  const [sessionId] = useState(() => randomUuid());
  const [view, setView] = useState<View>({ t: "loading" });
  const [reloadKey, setReloadKey] = useState(0);
  const session = useRef<Session | null>(null);
  const seedConsumed = useRef(false);
  const routeStateLocalId = (location.state as { localId?: string } | null)?.localId;
  const seedState = (location.state as { seed?: { title: string; text: string } } | null)?.seed;

  const routeKey = route.kind === "new" ? "new" : route.kind === "device" ? `d:${route.localId}` : `s:${route.captureId}`;

  const matchesSession = (): boolean => {
    const s = session.current;
    if (!s) return false;
    if (route.kind === "new") return s.localId === (routeStateLocalId ?? freshLocalId);
    if (route.kind === "device") return s.localId === route.localId || s.localId === routeStateLocalId;
    return s.serverId === route.captureId || (!!routeStateLocalId && s.localId === routeStateLocalId);
  };

  useEffect(() => {
    if (matchesSession()) return; // the open editor's own URL change: no remount, no load
    if (!ownerId) return;
    let alive = true;
    const ctrl = new AbortController();
    const set = (v: View): void => {
      if (alive) setView(v);
    };

    const editorFor = (init: EditorInit, probeGone = false): void => {
      session.current = { localId: init.localId, serverId: init.identity.serverCaptureId };
      set({ t: "editor", init, probeGone });
    };

    const run = async (): Promise<void> => {
      session.current = null;
      setView({ t: "loading" });

      if (route.kind === "new") {
        const seed = seedConsumed.current ? null : (seedState ?? null);
        seedConsumed.current = true;
        const fields: NoteFields = { ...EMPTY_FIELDS, title: seed?.title ?? "", text: seed?.text ?? "" };
        const identity: RowIdentity = { origin: "new", base: null, sessionId };
        editorFor({ localId: routeStateLocalId ?? freshLocalId, identity, fields, isNew: true });
        return;
      }

      if (route.kind === "device") {
        const row = await getDeviceNote(route.localId, ownerId);
        if (!alive) return;
        if (!row) {
          const moved = await getMovedServerId(route.localId);
          if (!alive) return;
          if (moved) {
            navigate(`/capture/${encodeURIComponent(moved)}`, { replace: true });
            return;
          }
          set({ t: "device_gone" });
          return;
        }
        if (row.server_capture_id) {
          navigate(`/capture/${encodeURIComponent(row.server_capture_id)}`, { replace: true, state: { localId: row.local_capture_id } });
          return;
        }
        const identity: RowIdentity = { origin: row.origin, base: row.base, sessionId };
        editorFor({ localId: row.local_capture_id, identity, fields: row.fields, isNew: false });
        return;
      }

      // A note on the server.
      const id = route.captureId;
      const row = await findRowForServerId(id, ownerId);
      if (!alive) return;
      const edit = hasUnsentContent(row) ? row : null;
      const cachedDetail = qc.getQueryData<CaptureDetail>(noteDetailKey(id));
      const cachedItem = qc
        .getQueryData<{ pages: Array<{ captures: Array<{ id: string; title?: string | null; text?: string | null; url?: string | null; in_chat: boolean; pinned?: boolean; attachment_count: number }> }> }>(NOTES_LIST_KEY)
        ?.pages.flatMap((p) => p.captures)
        .find((c) => c.id === id);

      const readOnly = (notice: string, retry: boolean): void => {
        const serverSide: Partial<NoteFields> | null = cachedDetail
          ? serverFields(cachedDetail)
          : cachedItem
            ? {
                title: cachedItem.title ?? "",
                text: cachedItem.text ?? "",
                url: cachedItem.url ?? null,
                in_chat: cachedItem.in_chat,
                pinned: cachedItem.pinned ?? false,
              }
            : null;
        let f: NoteFields | null = null;
        if (edit) f = applyDisplayRule(edit, serverSide);
        else if (serverSide) f = { ...EMPTY_FIELDS, ...serverSide };
        if (!f) {
          set({ t: "unavailable" });
          return;
        }
        set({
          t: "readonly",
          notice,
          retry,
          pendingNotice: edit ? "Your changes upload when you're back online." : undefined,
          note: {
            title: f.title,
            text: f.text,
            url: f.url,
            inChat: f.in_chat,
            pinned: f.pinned,
            tags: cachedDetail?.tags ?? edit?.tags ?? [],
            attachmentCount: cachedDetail ? cachedDetail.attachments.length : cachedItem ? cachedItem.attachment_count : null,
          },
        });
      };

      if (!online) {
        readOnly("You're offline. This note opens read-only until you're back online.", false);
        return;
      }

      // Online: always wait for a fresh read (a direct call with its own timeout, so React Query's
      // pause cannot turn it into an endless spinner).
      const timer = setTimeout(() => ctrl.abort(), noteOpenTimeoutMs());
      let detail: CaptureDetail;
      try {
        detail = await getCapture(client, id, { signal: ctrl.signal });
      } catch (e) {
        clearTimeout(timer);
        if (!alive) return;
        const status = e instanceof ApiError ? e.status : null;
        if (status === 404) {
          if (edit) {
            const identity: RowIdentity = { origin: edit.origin, serverCaptureId: id, base: edit.base, sessionId };
            editorFor({ localId: edit.local_capture_id, identity, fields: edit.fields, isNew: false }, true);
          } else {
            removeNoteFromCaches(qc, id);
            set({ t: "deleted" });
          }
          return;
        }
        if (status === 401) {
          set({ t: "error", message: describeCaptureError(e, "open this note").message, details: null });
          return;
        }
        if (status !== null && status >= 400 && status < 500 && status !== 429) {
          set({ t: "error", message: describeCaptureError(e, "open this note").message, details: null });
          return;
        }
        readOnly(UNREACHABLE_COPY, true);
        return;
      }
      clearTimeout(timer);
      if (!alive) return;
      qc.setQueryData(noteDetailKey(id), detail);

      const server = serverFields(detail);
      // A clean row has nothing unsent and may be behind the server. Left in place, a change back
      // to its old value (a tick, a pin) would not count as a change and would never be sent.
      const dropped = !!row && !edit && (await removeIfClean(row.local_capture_id, ownerId).catch(() => false));
      if (!alive) return;
      if (row && !dropped) {
        // An existing row for this note (a new note's row with a server id, or an edit row).
        const shown = edit ? applyDisplayRule(edit, server) : server;
        const identity: RowIdentity = { origin: row.origin, serverCaptureId: id, base: row.base ?? (edit ? null : server), sessionId };
        editorFor({ localId: row.local_capture_id, identity, fields: shown, isNew: false });
        return;
      }
      const identity: RowIdentity = { origin: "edit", serverCaptureId: id, base: server, sessionId };
      editorFor({ localId: `edit-${id}`, identity, fields: server, isNew: false });
    };

    void run().catch(() => {
      if (alive) setView({ t: "error", message: "Couldn't open this note.", details: null });
    });
    return () => {
      alive = false;
      ctrl.abort();
    };
    // `route` is derived from the path; `routeKey` is its identity. Reload on a reconnect while read-only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeKey, ownerId, reloadKey, routeStateLocalId]);

  // A read-only view reloads (editable) when the connection comes back.
  useEffect(() => {
    if (online && view.t === "readonly" && !view.retry) setReloadKey((n) => n + 1);
  }, [online, view]);

  const leave = useCallback((): void => {
    const idx = (window.history.state as { idx?: number } | null)?.idx;
    if (typeof idx === "number" && idx > 0) navigate(-1);
    else navigate("/capture");
  }, [navigate]);

  const onRowWritten = useCallback(
    (localId: string): void => {
      if (route.kind !== "new") return;
      navigate(`/capture/device/${encodeURIComponent(localId)}`, { replace: true, state: { localId } });
    },
    [navigate, route.kind],
  );

  const onServerId = useCallback(
    (serverId: string): void => {
      const s = session.current;
      if (s) s.serverId = serverId;
      navigate(`/capture/${encodeURIComponent(serverId)}`, {
        replace: true,
        state: { localId: s?.localId },
      });
    },
    [navigate],
  );

  const onForked = useCallback(
    (newLocalId: string): void => {
      session.current = null;
      navigate(`/capture/device/${encodeURIComponent(newLocalId)}`, { replace: true, state: { localId: newLocalId } });
    },
    [navigate],
  );

  switch (view.t) {
    case "loading":
      return (
        <div data-testid="note-loading">
          <LoadingPlaceholder label="Opening note…">
            <SkeletonText lines={4} />
          </LoadingPlaceholder>
        </div>
      );
    case "editor":
      return (
        <NoteEditor
          key={view.init.localId}
          init={view.init}
          ownerId={ownerId}
          probeGone={view.probeGone}
          onRowWritten={onRowWritten}
          onServerId={onServerId}
          onForked={onForked}
        />
      );
    case "readonly":
      return (
        <NoteReadOnly
          note={view.note}
          notice={view.notice}
          pendingNotice={view.pendingNotice}
          onBack={leave}
          onRetry={view.retry ? () => setReloadKey((n) => n + 1) : undefined}
        />
      );
    case "unavailable":
      return (
        <EmptyState
          title="This note isn't available offline."
          helperText="It shows here when you're back online."
          actions={[{ label: "Back to notes", href: "/capture" }]}
        />
      );
    case "deleted":
      return (
        <EmptyState title="This note was deleted." actions={[{ label: "Back to notes", href: "/capture" }]}>
          <Link to="/capture" className="sr-only">
            Back to notes
          </Link>
        </EmptyState>
      );
    case "device_gone":
      return <EmptyState title="This note is gone." actions={[{ label: "Back to notes", href: "/capture" }]} />;
    case "error":
      return (
        <ErrorState
          message={view.message}
          details={view.details}
          actions={[{ label: "Back to notes", href: "/capture" }]}
        />
      );
  }
}
