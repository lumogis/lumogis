// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Shows a secret once (a new key, a generated password) with a Copy button.
// Rebuilt on the shared Dialog in LUM-993 plan B Pass 5; props unchanged so
// callers keep working. Base UI returns focus to whatever opened it.
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { Button } from "../../components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../../components/ui/dialog";

export interface CopyOnceModalProps {
  open: boolean;
  title: string;
  plaintext: string;
  onClose: () => void;
  extraBanner?: ReactNode;
  /** What to do with it; the password manager line unless given. */
  hint?: string;
}

export function CopyOnceModal({ open, title, plaintext, onClose, extraBanner, hint }: CopyOnceModalProps): JSX.Element {
  const [copied, setCopied] = useState(false);
  const [byHand, setByHand] = useState(false);
  const copyBtnRef = useRef<HTMLButtonElement>(null);
  const textRef = useRef<HTMLPreElement>(null);

  useEffect(() => {
    if (!open) {
      setCopied(false);
      setByHand(false);
    }
  }, [open]);

  const onCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(plaintext);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // A home on plain http gives a page no clipboard: select the text for copying by hand.
      if (textRef.current) window.getSelection()?.selectAllChildren(textRef.current);
      setByHand(true);
    }
  }, [plaintext]);

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? undefined : onClose())}>
      {/* LUM-1048 (P5): no X on purpose — a token shown once; its exit is the footer button. */}
      <DialogContent showCloseButton={false} initialFocus={copyBtnRef} className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>Save this now. It will not be shown again.</DialogDescription>
        </DialogHeader>
        {extraBanner}
        <pre ref={textRef} className="m-0 rounded-md bg-muted p-3 font-mono text-sm break-all whitespace-pre-wrap">{plaintext}</pre>
        <p className="m-0 text-xs text-muted-foreground">
          {hint ?? "Paste it into your password manager, then clear your clipboard."}
        </p>
        {byHand ? (
          <p role="status" className="m-0 text-sm">
            This browser doesn&apos;t let the page copy. The text is selected: copy it with Ctrl+C, or Cmd+C on a Mac.
          </p>
        ) : null}
        <DialogFooter showCloseButton>
          <Button ref={copyBtnRef} type="button" onClick={() => void onCopy()}>
            {copied ? "Copied" : "Copy to clipboard"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
