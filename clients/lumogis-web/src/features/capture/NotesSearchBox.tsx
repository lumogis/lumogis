// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The search box above the notes (LUM-977 step 3). The query lives in the URL (`/capture?q=milk`,
// replaced, not pushed), so Back from a note returns to the same results.

import { Search, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { MAX_SEARCH_CHARS, searchTerm } from "./useNotesSearch";

export const SEARCH_DEBOUNCE_MS = 250;

export function NotesSearchBox(): JSX.Element {
  const location = useLocation();
  const navigate = useNavigate();
  const inUrl = new URLSearchParams(location.search).get("q") ?? "";
  const [value, setValue] = useState(inUrl);
  const written = useRef(inUrl);
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const here = useRef({ location, navigate });
  here.current = { location, navigate };

  // The URL changed by something other than this box (the nav link, history): follow it.
  useEffect(() => {
    if (inUrl === written.current) return;
    clearTimeout(timer.current); // words typed just before must not put the old search back
    written.current = inUrl;
    setValue(inUrl);
  }, [inUrl]);

  useEffect(() => () => clearTimeout(timer.current), []);

  const write = (term: string): void => {
    if (term === written.current) return;
    written.current = term;
    const { location: at, navigate: go } = here.current;
    const next = new URLSearchParams(at.search);
    if (term) next.set("q", term);
    else next.delete("q");
    // The hash can hold what the browser button sent and nobody saved yet (`ShareReview.tsx`).
    go({ search: next.toString(), hash: at.hash }, { replace: true });
  };

  const onType = (next: string): void => {
    setValue(next);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => write(searchTerm(next)), SEARCH_DEBOUNCE_MS);
  };

  const clear = (): void => {
    clearTimeout(timer.current);
    setValue("");
    write("");
  };

  return (
    <div role="search" className="relative mb-3">
      <Search aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
      <Input
        type="text"
        enterKeyHint="search"
        aria-label="Search your notes"
        placeholder="Search your notes"
        maxLength={MAX_SEARCH_CHARS}
        value={value}
        onChange={(e) => onType(e.target.value)}
        className="pl-8 pr-10"
      />
      {value ? (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Clear search"
          className="absolute right-0 top-1/2 -translate-y-1/2"
          onClick={clear}
        >
          <X aria-hidden="true" />
        </Button>
      ) : null}
    </div>
  );
}
