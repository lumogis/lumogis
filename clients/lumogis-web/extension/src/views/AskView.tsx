// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { useState, type FormEvent, type JSX } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

import { COPY } from "../copy";
import { siteFromInput } from "../siteAccess";
import { MUST_MAX, WORDS_MAX, type Wish } from "../wish";
import { chosenHost, OTHER, type SiteChoice } from "./siteChoice";
import { SitePicker } from "./SitePicker";
import { Notice, ViewTitle } from "./shared";

export type Form = SiteChoice & { words: string; maxPrice: string; distance: string; must: string };

/** A positive number, null when empty, NaN when it is something else. */
function optional(text: string): number | null {
  if (!text.trim()) return null;
  const value = Number(text.trim().replace(",", "."));
  return value > 0 && Number.isFinite(value) ? value : NaN;
}

export function AskView({
  form,
  allowed,
  homeHost,
  notice,
  disabled,
  onChange,
  onRemove,
  onSearch,
}: {
  form: Form;
  allowed: string[];
  homeHost: string;
  notice: string;
  disabled: boolean;
  onChange: (next: Form) => void;
  onRemove: (host: string) => void;
  onSearch: (wish: Wish, host: string) => void;
}): JSX.Element {
  const [error, setError] = useState("");
  const set = (part: Partial<Form>): void => onChange({ ...form, ...part });

  const submit = (event: FormEvent): void => {
    event.preventDefault();
    const wish = { words: form.words.trim(), maxPrice: optional(form.maxPrice), distanceKm: optional(form.distance), must: form.must.trim() };
    if (!wish.words) return setError(COPY.wordsMissing);
    if (Number.isNaN(wish.maxPrice) || Number.isNaN(wish.distanceKm)) return setError(COPY.badNumber);
    let host = chosenHost(form);
    if (form.picked === OTHER) {
      const typed = siteFromInput(form.typed, homeHost);
      if ("error" in typed) return setError(typed.error);
      host = typed.host;
    }
    setError("");
    onSearch(wish, host);
  };

  return (
    <form className="flex flex-col gap-3" onSubmit={submit}>
      <ViewTitle>{COPY.askTitle}</ViewTitle>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="words">{COPY.words}</Label>
        <Input id="words" maxLength={WORDS_MAX} value={form.words} onChange={(e) => set({ words: e.target.value })} />
      </div>
      <div className="grid grid-cols-2 items-end gap-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="max-price">{COPY.maxPrice}</Label>
          <Input id="max-price" inputMode="decimal" value={form.maxPrice} onChange={(e) => set({ maxPrice: e.target.value })} />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="distance">{COPY.distance}</Label>
          <Input id="distance" inputMode="numeric" value={form.distance} onChange={(e) => set({ distance: e.target.value })} />
        </div>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="must">{COPY.must}</Label>
        <Textarea id="must" rows={2} maxLength={MUST_MAX} placeholder={COPY.mustPlaceholder} value={form.must} onChange={(e) => set({ must: e.target.value })} />
      </div>
      <SitePicker choice={form} allowed={allowed} onChange={(choice) => set(choice)} onRemove={onRemove} />
      {error || notice ? <Notice alert>{error || notice}</Notice> : null}
      <Button type="submit" disabled={disabled}>
        {COPY.search}
      </Button>
    </form>
  );
}
