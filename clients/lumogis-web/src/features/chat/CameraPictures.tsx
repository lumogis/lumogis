// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the cameras saw, under an answer that mentions it. Made on this computer: the picture,
// read through Lumogis each time the answer is opened and first comes on screen. Made anywhere
// else: a link to Frigate's own page, and the picture is never asked for.

import { useCallback, useEffect, useRef, useState } from "react";

import { fetchCameraLink, fetchCameraPicture } from "../../api/cameraPictures";
import type { ChatRoute, StepPicture } from "../../api/chat";
import { ApiError } from "../../api/client";
import { useAuth } from "../../auth/AuthProvider";
import { Button } from "../../components/ui/button";
import { useBlobUrl } from "../../lib/useBlobUrl";
import { isWebUrl } from "./sourceNames";

/** True once the element has come within 200 px of the screen. */
function useNearScreen(): [(el: HTMLElement | null) => void, boolean] {
  const [el, setEl] = useState<HTMLElement | null>(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (near || el === null) return;
    // `scrollMargin` gives the same 200 px inside the chat's own scroller, where a browser has it.
    const options: IntersectionObserverInit & { scrollMargin: string } = { rootMargin: "200px", scrollMargin: "200px" };
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) setNear(true);
    }, options);
    observer.observe(el);
    return () => observer.disconnect();
  }, [el, near]);
  return [useCallback((node: HTMLElement | null) => setEl(node), []), near];
}

function Failure({ error, onRetry }: { error: unknown; onRetry: () => void }): JSX.Element {
  const code = error instanceof ApiError ? error.code : undefined;
  if (code === "picture_gone") return <span>This picture is no longer available.</span>;
  if (code === "house_off") return <span>The house connection is off.</span>;
  return (
    <span className="inline-flex flex-wrap items-center justify-center gap-2">
      The picture couldn&apos;t be loaded.
      <Button type="button" size="sm" variant="outline" onClick={onRetry}>
        Try again
      </Button>
    </span>
  );
}

/** One read of one picture. A retry mounts a new one, so nothing of a failed read is left. */
function Shot({ picture, near, onRetry }: { picture: StepPicture; near: boolean; onRetry: () => void }): JSX.Element {
  const { client } = useAuth();
  const { url, failed, error } = useBlobUrl(() => fetchCameraPicture(client, picture.event_id), near, picture.event_id);
  // The bytes arrived, but this browser cannot decode them.
  const [unreadable, setUnreadable] = useState(false);
  return url !== null && !unreadable ? (
    <img
      src={url}
      alt={picture.caption}
      onError={() => setUnreadable(true)}
      className="aspect-video w-full rounded-lg bg-muted object-contain"
    />
  ) : (
    <div className="flex aspect-video w-full items-center justify-center rounded-lg bg-muted p-2 text-center text-xs text-muted-foreground">
      {failed || unreadable ? <Failure error={error} onRetry={onRetry} /> : <span>Loading picture</span>}
    </div>
  );
}

function Picture({ picture }: { picture: StepPicture }): JSX.Element {
  const [ref, near] = useNearScreen();
  const [attempt, setAttempt] = useState(0);
  return (
    <figure ref={ref} className="m-0 flex min-w-0 flex-col gap-1">
      <Shot key={attempt} picture={picture} near={near} onRetry={() => setAttempt((n) => n + 1)} />
      <figcaption className="text-xs break-words text-muted-foreground">{picture.caption}</figcaption>
    </figure>
  );
}

type Link = { state: "loading" } | { state: "found"; url: string | null } | { state: "failed"; error: unknown };

function CameraLink({ picture }: { picture: StepPicture }): JSX.Element {
  const { client } = useAuth();
  const [ref, near] = useNearScreen();
  const [attempt, setAttempt] = useState(0);
  const [link, setLink] = useState<Link>({ state: "loading" });
  const clientRef = useRef(client);
  clientRef.current = client;
  useEffect(() => {
    if (!near) return;
    let alive = true;
    void (async () => {
      setLink({ state: "loading" });
      try {
        const url = await fetchCameraLink(clientRef.current, picture.event_id);
        if (alive) setLink({ state: "found", url });
      } catch (error) {
        if (alive) setLink({ state: "failed", error });
      }
    })();
    return () => {
      alive = false;
    };
  }, [near, picture.event_id, attempt]);
  return (
    <li ref={ref} className="break-words">
      {link.state === "found" && link.url !== null && isWebUrl(link.url) ? (
        <a href={link.url} target="_blank" rel="noopener noreferrer" className="underline">
          Open in Frigate: {picture.caption}
        </a>
      ) : (
        <>
          <span>{picture.caption}</span>
          <span className="block text-xs text-muted-foreground">
            {link.state === "found" ? "Open Frigate to see it." : null}
            {link.state === "failed" ? <Failure error={link.error} onRetry={() => setAttempt((n) => n + 1)} /> : null}
          </span>
        </>
      )}
    </li>
  );
}

export function CameraPictures({ pictures, route }: { pictures: StepPicture[]; route: ChatRoute | null }): JSX.Element | null {
  if (pictures.length === 0) return null;
  if (route?.path !== "local") {
    return (
      <ul className="m-0 mt-2 flex list-none flex-col gap-1 p-0 text-sm" data-testid="camera-links">
        {pictures.map((p) => (
          <CameraLink key={p.event_id} picture={p} />
        ))}
      </ul>
    );
  }
  return (
    <div
      className={`mt-2 grid w-full gap-2 ${pictures.length === 1 ? "max-w-md" : "grid-cols-2"}`}
      data-testid="camera-pictures"
    >
      {pictures.map((p) => (
        <Picture key={p.event_id} picture={p} />
      ))}
    </div>
  );
}
