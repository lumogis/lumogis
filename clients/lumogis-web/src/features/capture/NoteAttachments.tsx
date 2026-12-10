// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A note's photos and recordings (LUM-977 step 2b). The list is the row's attachments (pending and
// rejected ones shown from their Blob, uploaded ones by their server id) plus the detail's
// attachments the row does not name, so a photo stays on screen after its upload deletes the local
// Blob. Photos show as thumbnails (object URLs, revoked on unmount); a recording fetches its Blob on
// first play. Transcript state follows what the server writes: `complete`, `failed`, or no row.

import { ImageOff, Play } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import {
  fetchCaptureAttachmentBlob,
  type CaptureDetail,
  type CaptureTranscriptSummary,
} from "../../api/captures";
import type { ApiClient } from "../../api/client";
import { Button } from "../../components/ui/button";
import { getDeviceAttachmentBlob, type DeviceAttachment } from "../../pwa/captureOutbox";
import { mergeAttachmentItems, type AttachmentItem, type MemoryItem } from "./noteAttachmentItems";

function newestTranscript(all: CaptureTranscriptSummary[], attachmentId: string): CaptureTranscriptSummary | undefined {
  return all
    .filter((t) => t.attachment_id === attachmentId)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
}

function useBlobUrl(load: () => Promise<Blob | null>, enabled: boolean, key: string): { url: string | null; failed: boolean } {
  const [state, setState] = useState<{ url: string | null; failed: boolean }>({ url: null, failed: false });
  const loadRef = useRef(load);
  loadRef.current = load;
  const current = useRef<string | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    void (async () => {
      try {
        const blob = await loadRef.current();
        if (!alive) return;
        if (!blob) {
          setState((s) => ({ url: s.url, failed: s.url === null }));
          return;
        }
        const next = URL.createObjectURL(blob);
        // The new URL is in place before the old one is revoked, so a photo never flashes broken.
        const old = current.current;
        current.current = next;
        setState({ url: next, failed: false });
        if (old) URL.revokeObjectURL(old);
      } catch {
        if (alive) setState((s) => ({ url: s.url, failed: s.url === null }));
      }
    })();
    return () => {
      alive = false;
    };
  }, [enabled, key]);
  useEffect(
    () => () => {
      if (current.current) URL.revokeObjectURL(current.current);
      current.current = null;
    },
    [],
  );
  return state;
}

interface ItemProps {
  client: ApiClient;
  localId: string;
  ownerId: string;
  serverId?: string;
  item: AttachmentItem;
  detail?: CaptureDetail;
  awaiting: boolean;
  uploading: boolean;
  online: boolean;
  disabled?: boolean;
  onRemove: (item: AttachmentItem) => void;
  onTranscribe: (serverAttachmentId: string) => void;
  transcribing: boolean;
}

function Item(p: ItemProps): JSX.Element {
  const { item } = p;
  const [play, setPlay] = useState(false);
  const loadBlob = async (): Promise<Blob | null> => {
    if (item.local && item.local.blob_key) return getDeviceAttachmentBlob(p.localId, p.ownerId, item.local.local_attachment_id);
    if (item.serverAttachmentId && p.serverId) return fetchCaptureAttachmentBlob(p.client, p.serverId, item.serverAttachmentId);
    return null;
  };
  const wantsMedia = item.kind === "image" || play;
  const { url, failed } = useBlobUrl(loadBlob, wantsMedia, `${item.key}:${item.state}:${item.local?.blob_key ?? ""}`);

  const removeLabel = item.kind === "image" ? "Remove photo" : "Remove recording";
  const needsNet = item.state === "uploaded" && !p.online;
  const transcript =
    item.kind === "audio" && item.serverAttachmentId && p.detail
      ? newestTranscript(p.detail.transcripts ?? [], item.serverAttachmentId)
      : undefined;

  let status: string | null = null;
  if (item.state === "pending") status = p.uploading && p.online ? "Uploading…" : "Waiting to upload";
  if (item.state === "rejected") status = item.error ?? "This couldn't be added.";

  return (
    <li data-testid={`note-attachment-${item.kind}`} className="flex flex-col gap-1.5 rounded-lg border p-2">
      <div className="flex items-center justify-between gap-2">
        {item.kind === "image" ? (
          url ? (
            <img src={url} alt="Photo" className="max-h-48 rounded-md object-contain" />
          ) : (
            <span className="inline-flex size-16 items-center justify-center rounded-md bg-muted text-muted-foreground" data-testid="thumb-placeholder">
              <ImageOff aria-hidden="true" className="size-5" />
              <span className="sr-only">{failed ? "Photo couldn't load" : "Photo"}</span>
            </span>
          )
        ) : url ? (
          <audio controls src={url} className="max-w-full" data-testid="note-audio" />
        ) : (
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-label="Play recording"
            onClick={() => setPlay(true)}
          >
            <Play aria-hidden="true" />
            {failed ? "Couldn't load" : "Recording"}
          </Button>
        )}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={removeLabel}
          disabled={p.disabled || needsNet}
          title={needsNet ? "Needs a connection." : undefined}
          onClick={() => p.onRemove(item)}
        >
          Remove
        </Button>
      </div>
      {status ? (
        <p className="m-0 text-xs text-muted-foreground" role={item.state === "rejected" ? "alert" : undefined}>
          {status}
        </p>
      ) : null}
      {needsNet ? <p className="m-0 text-xs text-muted-foreground">Needs a connection.</p> : null}
      {item.kind === "audio" && item.state === "uploaded" ? (
        <div className="text-sm" data-testid="note-transcript">
          {transcript?.transcript_status === "complete" ? (
            <p className="m-0 whitespace-pre-wrap">{transcript.transcript_text}</p>
          ) : transcript?.transcript_status === "failed" ? (
            <p className="m-0 flex flex-wrap items-center gap-2">
              Transcription failed
              <TranscribeButton {...p} />
            </p>
          ) : p.awaiting ? (
            <p className="m-0 text-muted-foreground">Transcribing…</p>
          ) : (
            <p className="m-0 flex flex-wrap items-center gap-2 text-muted-foreground">
              No transcript yet
              <TranscribeButton {...p} />
            </p>
          )}
        </div>
      ) : null}
    </li>
  );
}

function TranscribeButton(p: ItemProps): JSX.Element {
  return (
    <Button
      type="button"
      size="sm"
      variant="outline"
      disabled={p.disabled || !p.online || p.transcribing}
      title={!p.online ? "Needs a connection." : undefined}
      onClick={() => p.item.serverAttachmentId && p.onTranscribe(p.item.serverAttachmentId)}
    >
      Transcribe
    </Button>
  );
}

export interface NoteAttachmentsProps {
  client: ApiClient;
  localId: string;
  ownerId: string;
  serverId?: string;
  rowAttachments: DeviceAttachment[];
  detail?: CaptureDetail;
  memoryItems: MemoryItem[];
  /** Server attachment ids of recordings whose transcript is being polled for. */
  awaitingTranscript: ReadonlySet<string>;
  uploading: boolean;
  online: boolean;
  disabled?: boolean;
  transcribingId?: string | null;
  onRemove: (item: AttachmentItem) => void;
  onTranscribe: (serverAttachmentId: string) => void;
  onDownloadMemory: (item: MemoryItem) => void;
  onDiscardMemory: (item: MemoryItem) => void;
}

export function NoteAttachments(p: NoteAttachmentsProps): JSX.Element | null {
  const items = mergeAttachmentItems(p.rowAttachments, p.detail?.attachments);
  if (items.length === 0 && p.memoryItems.length === 0) return null;
  return (
    <section aria-label="Photos and recordings" className="flex flex-col gap-2" data-testid="note-attachments">
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {items.map((item) => (
          <Item
            key={item.key}
            client={p.client}
            localId={p.localId}
            ownerId={p.ownerId}
            serverId={p.serverId}
            item={item}
            detail={p.detail}
            awaiting={!!item.serverAttachmentId && p.awaitingTranscript.has(item.serverAttachmentId)}
            uploading={p.uploading}
            online={p.online}
            disabled={p.disabled}
            onRemove={p.onRemove}
            onTranscribe={p.onTranscribe}
            transcribing={p.transcribingId === item.serverAttachmentId}
          />
        ))}
        {p.memoryItems.map((m) => (
          <li key={m.id} data-testid="note-memory-item" className="flex flex-col gap-1.5 rounded-lg border border-destructive/40 p-2">
            <p className="m-0 text-sm" role="alert">
              Not kept on this device: {m.reason}
            </p>
            <div className="flex gap-2">
              <Button type="button" size="sm" variant="outline" onClick={() => p.onDownloadMemory(m)}>
                Download
              </Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => p.onDiscardMemory(m)}>
                Discard
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
