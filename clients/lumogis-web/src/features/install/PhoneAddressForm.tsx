// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — type (or correct) this computer's home network address. Phone page only; the tour
// never renders an input. It never calls Core itself: the one-time look-up for an admin lives in
// PhoneAppBody (R12), which stays mounted while this form opens and closes.

import { useState, type FormEvent, type JSX } from "react";

import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { INSTALL_COPY } from "../../copy/install";
import { SECURE_ADDRESS_DOCS_URL } from "../../copy/docLinks";
import type { PhoneAddress } from "../../pwa/install/phoneAddress";

export interface PhoneAddressFormProps {
  address: PhoneAddress;
  saveTyped: (raw: string) => "ok" | "invalid";
  clearTyped: () => void;
  detecting: boolean;
  detectFailed: boolean;
  /** Undefined hides "Look again" (detection cannot work here). */
  onDetectAgain?: () => void;
  /** Open with no way to close (no address known); otherwise folded under "Use a different address". */
  defaultOpen: boolean;
}

export function PhoneAddressForm({
  address,
  saveTyped,
  clearTyped,
  detecting,
  detectFailed,
  onDetectAgain,
  defaultOpen,
}: PhoneAddressFormProps): JSX.Element {
  const [userOpen, setUserOpen] = useState(false);
  // The admin's address can arrive after the form mounts (the one-time look-up); until the person
  // types, the field shows whatever Core found.
  const [typed, setValue] = useState<string | null>(null);
  const value = typed ?? (address.source === "admin-prefill" ? (address.url ?? "") : "");
  const [invalid, setInvalid] = useState(false);
  const open = defaultOpen || userOpen;

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    const result = saveTyped(value);
    setInvalid(result === "invalid");
    if (result === "ok") setValue(null);
  };

  const fields = (
    <form onSubmit={onSubmit} className="flex flex-col gap-2" noValidate>
      <Label htmlFor="phone-address-input">{INSTALL_COPY.formLabel}</Label>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          id="phone-address-input"
          className="max-w-xs"
          inputMode="url"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          placeholder="192.168.1.20"
          value={value}
          aria-invalid={invalid || undefined}
          aria-describedby={invalid ? "phone-address-invalid" : undefined}
          onChange={(e) => {
            setValue(e.target.value);
            setInvalid(false);
          }}
        />
        <Button type="submit">{INSTALL_COPY.save}</Button>
        {address.source === "stored" ? (
          <Button type="button" variant="ghost" onClick={clearTyped}>
            {INSTALL_COPY.forget}
          </Button>
        ) : null}
      </div>
      {invalid ? (
        <p id="phone-address-invalid" role="alert" className="m-0 text-sm text-destructive">
          {INSTALL_COPY.invalidAddress}
        </p>
      ) : null}
      {detecting ? <p className="m-0 text-sm text-muted-foreground">{INSTALL_COPY.detecting}</p> : null}
      {detectFailed && !detecting ? (
        <p className="m-0 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          {INSTALL_COPY.detectFailed}
        </p>
      ) : null}
      {detectFailed && onDetectAgain ? (
        <div>
          <Button type="button" variant="ghost" size="sm" disabled={detecting} onClick={onDetectAgain}>
            {INSTALL_COPY.detectAgain}
          </Button>
        </div>
      ) : null}
      <p className="m-0 text-sm text-muted-foreground">
        {INSTALL_COPY.howToFind}{" "}
        <a href={SECURE_ADDRESS_DOCS_URL} target="_blank" rel="noopener noreferrer" className="text-accent-text underline underline-offset-2">
          {INSTALL_COPY.howToFindLink}
        </a>
      </p>
    </form>
  );

  return (
    <Collapsible open={open} onOpenChange={(next) => setUserOpen(next)}>
      {defaultOpen ? null : (
        <CollapsibleTrigger render={<Button type="button" variant="ghost" size="sm" className="-ml-2" />}>
          {INSTALL_COPY.useDifferentAddress}
        </CollapsibleTrigger>
      )}
      <CollapsibleContent className="pt-2">{fields}</CollapsibleContent>
    </Collapsible>
  );
}
