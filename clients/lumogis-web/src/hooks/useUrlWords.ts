// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The words of a search box kept in the URL (`?q=`, replaced, not pushed), so Back from an opened
// result returns to the same search.

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { useDebounced } from "./useDebounced";

/** `raw` is what the box shows; `query` is the same after a 300 ms pause. */
export function useUrlWords(): { raw: string; setRaw: (v: string) => void; query: string } {
  const [params, setParams] = useSearchParams();
  const inUrl = params.get("q") ?? "";
  const [raw, setRaw] = useState(inUrl);
  const query = useDebounced(raw, 300);

  // `written` is the last value read from or written to the URL: nothing is written on mount, and a
  // URL change from history updates the box without being written back.
  const written = useRef(inUrl);
  const setParamsRef = useRef(setParams);
  setParamsRef.current = setParams;
  useEffect(() => {
    if (inUrl === written.current) return;
    written.current = inUrl;
    setRaw(inUrl);
  }, [inUrl]);
  useEffect(() => {
    if (query !== raw || query === written.current) return;
    written.current = query;
    setParamsRef.current(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (query) next.set("q", query);
        else next.delete("q");
        return next;
      },
      { replace: true },
    );
  }, [query, raw]);

  return { raw, setRaw, query };
}
