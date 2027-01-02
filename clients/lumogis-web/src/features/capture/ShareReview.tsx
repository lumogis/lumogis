// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Save this to your notes?" (LUM-978): everything that reaches the notes from outside Lumogis (an
// Android share, a filled-in link from the browser button) is shown first and saved on a tap.
// Another website can open the same addresses, and a note is something chat reads.

import { useEffect, useMemo, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";

import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { notifyInfo } from "../../copy/feedback";
import { listWaitingShares, saveShare, whereIsShare, type WaitingShare } from "../../pwa/receiveShares";
import { deleteShare, type SharedPhoto } from "../../pwa/shareInbox";
import { shareSeed } from "./sharePrefill";

function Photo({ photo }: { photo: SharedPhoto }): JSX.Element | null {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    const u = URL.createObjectURL(new Blob([photo.buffer], { type: photo.type }));
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [photo]);
  return url ? <img src={url} alt="Shared photo" className="size-20 rounded-md object-cover" /> : null;
}

function Item(props: {
  title: string;
  text: string;
  photos?: SharedPhoto[];
  busy: boolean;
  onSave: () => void;
  onDiscard: () => void;
}): JSX.Element {
  const { title, text, photos = [], busy, onSave, onDiscard } = props;
  return (
    <li data-testid="share-review-item" className="flex flex-col gap-2 border-b py-3 first:pt-0 last:border-b-0 last:pb-0">
      {title ? <p className="m-0 text-sm font-medium break-words">{title}</p> : null}
      {text ? <p className="m-0 max-h-48 overflow-y-auto text-sm break-words whitespace-pre-wrap">{text}</p> : null}
      {photos.length > 0 ? (
        <div className="flex flex-wrap gap-2">
          {photos.map((p, i) => (
            <Photo key={i} photo={p} />
          ))}
        </div>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={busy} onClick={onSave}>
          Save note
        </Button>
        <Button type="button" variant="ghost" disabled={busy} onClick={onDiscard}>
          Don&apos;t save
        </Button>
      </div>
    </li>
  );
}

export function ShareReview({ ownerId }: { ownerId: string }): JSX.Element | null {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const shareId = searchParams.get("share");
  const { hash } = useLocation();
  // The browser button puts its words behind the `#`, which browsers never send to a server.
  const seed = useMemo(
    () => shareSeed(new URLSearchParams(hash.slice(1))) ?? shareSeed(searchParams),
    [hash, searchParams],
  );
  const [shares, setShares] = useState<WaitingShare[]>([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!ownerId) return;
    let alive = true;
    void (async () => {
      const waiting = await listWaitingShares(ownerId).catch(() => []);
      if (!alive) return;
      setShares(waiting);
      if (!shareId || waiting.some((s) => s.id === shareId)) return;
      const where = await whereIsShare(shareId, ownerId).catch(() => "missing" as const);
      if (!alive) return;
      if (where === "note") {
        navigate(`/capture/device/${encodeURIComponent(shareId)}`, { replace: true });
        return;
      }
      notifyInfo(
        where === "someone_else"
          ? "This was shared while someone else was signed in here. They can save it when they sign in."
          : "Lumogis didn't receive anything it can save. Share it again.",
      );
      navigate("/capture", { replace: true });
    })();
    return () => {
      alive = false;
    };
  }, [shareId, ownerId, navigate]);

  if (!seed && shares.length === 0) return null;

  const act = async (work: () => Promise<void>): Promise<void> => {
    setBusy(true);
    try {
      await work();
    } catch {
      notifyInfo("That didn't work. Try again.");
    } finally {
      setBusy(false);
    }
  };
  const save = (id: string): Promise<void> =>
    act(async () => {
      const outcome = await saveShare(id, ownerId);
      if (outcome === "no_room") {
        notifyInfo(
          "There's no room for these photos on this device right now. They stay here. Let waiting notes upload, or remove some photos or recordings, then save again. This includes notes from other people who use this device.",
        );
        return;
      }
      if (outcome === "gone") {
        notifyInfo("This isn't on this device any more. Share it again.");
        setShares((all) => all.filter((s) => s.id !== id));
        if (id === shareId) navigate("/capture", { replace: true });
        return;
      }
      navigate(`/capture/device/${encodeURIComponent(id)}`, { replace: true });
    });
  const discard = (id: string): Promise<void> =>
    act(async () => {
      await deleteShare(id);
      setShares((all) => all.filter((s) => s.id !== id));
      if (id === shareId) navigate("/capture", { replace: true });
    });

  return (
    <div data-testid="share-review">
      <PageSection
        title="Save this to your notes?"
        description="Save it only if you shared it yourself. A website can send things here too."
      >
        <ul className="m-0 flex list-none flex-col p-0">
          {seed ? (
            <Item
              {...seed}
              busy={busy}
              onSave={() => navigate("/capture/new", { replace: true, state: { seed } })}
              onDiscard={() => navigate("/capture", { replace: true })}
            />
          ) : null}
          {shares.map((s) => (
            <Item key={s.id} {...s} busy={busy} onSave={() => void save(s.id)} onDiscard={() => void discard(s.id)} />
          ))}
        </ul>
      </PageSection>
    </div>
  );
}
