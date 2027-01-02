// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { useState, type FormEvent, type JSX } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

import { CodeError, connect, type Connection } from "../connection";
import { COPY, ENDINGS } from "../copy";
import { HomeError, homeFor } from "../home";
import { Notice, ViewTitle } from "./shared";

function sentenceFor(error: unknown): string {
  if (error instanceof CodeError) return error.message;
  if (error instanceof HomeError && error.code === "disconnected") return COPY.codeRefused;
  return ENDINGS.home_unreachable;
}

export function ConnectView({ onConnected }: { onConnected: (c: Connection) => void }): JSX.Element {
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = (event: FormEvent): void => {
    event.preventDefault();
    setError("");
    setBusy(true);
    // connect() asks Chrome before its first await, while this press still counts.
    connect(code, (c) => homeFor(c).status()).then(onConnected, (e: unknown) => {
      setError(sentenceFor(e));
      setBusy(false);
    });
  };

  return (
    <form className="flex flex-col gap-3" onSubmit={submit}>
      <ViewTitle>{COPY.connectTitle}</ViewTitle>
      <p className="m-0 text-sm text-muted-foreground">{COPY.connectHelp}</p>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="code">{COPY.codeLabel}</Label>
        <Textarea id="code" rows={4} className="font-mono text-xs break-all" value={code} onChange={(e) => setCode(e.target.value)} />
      </div>
      {error ? <Notice alert>{error}</Notice> : null}
      <Button type="submit" disabled={!code.trim() || busy}>
        {busy ? COPY.connecting : COPY.connect}
      </Button>
    </form>
  );
}
