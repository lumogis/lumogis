// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A signed-in picture or recording as an object URL. Auth is a bearer token, so a plain `src`
// would 401: the caller loads a Blob, and the URL made from it is revoked on unmount.

import { useEffect, useRef, useState } from "react";

export interface BlobUrl {
  url: string | null;
  failed: boolean;
  /** What `load` threw, when it did and there is nothing to show. */
  error: unknown;
}

/** `key` names what is loaded: a new key loads again, and forgets an earlier failure. */
export function useBlobUrl(load: () => Promise<Blob | null>, enabled: boolean, key: string): BlobUrl {
  const [state, setState] = useState<BlobUrl>({ url: null, failed: false, error: null });
  const loadRef = useRef(load);
  loadRef.current = load;
  const current = useRef<string | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    void (async () => {
      // A URL already shown stays until its successor is ready, so a photo never flashes broken.
      setState((s) => (s.failed ? { url: s.url, failed: false, error: null } : s));
      try {
        const blob = await loadRef.current();
        if (!alive) return;
        if (!blob) {
          setState((s) => ({ url: s.url, failed: s.url === null, error: null }));
          return;
        }
        const next = URL.createObjectURL(blob);
        // The new URL is in place before the old one is revoked.
        const old = current.current;
        current.current = next;
        setState({ url: next, failed: false, error: null });
        if (old) URL.revokeObjectURL(old);
      } catch (error) {
        if (alive) setState((s) => ({ url: s.url, failed: s.url === null, error: s.url === null ? error : null }));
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
