// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Copy to the clipboard and report "copied" for two seconds (LUM-1015, lifted from
// MetadataCaption). LUM-1047: `copyRich` writes formatted HTML next to the plain text, and a
// refused clipboard is no longer silent: `failed` is true for two seconds and one error
// toast says so.
//
// Both go through `run(write)`, which calls `write()` BEFORE its first `await` (P12): Safari
// refuses a clipboard write made after the click's task has ended.

import { useCallback, useEffect, useRef, useState } from "react";

import { notifyError } from "@/copy/feedback";

export const COPIED_MS = 2000;
export const COPY_FAILED_COPY = "Couldn't copy. Select the text and copy it instead.";

/**
 * Write one clipboard item holding both types; fall back to plain text. Rejects only when
 * both fail. The `ClipboardItem` is built and `write` is called synchronously, before the
 * first `await`: Safari refuses a clipboard write made after the click's task has ended.
 */
export async function writeRich(html: string, plain: string): Promise<void> {
  if (typeof ClipboardItem === "function" && typeof navigator.clipboard?.write === "function") {
    try {
      await navigator.clipboard.write([
        new ClipboardItem({
          "text/html": Promise.resolve(new Blob([html], { type: "text/html" })),
          "text/plain": Promise.resolve(new Blob([plain], { type: "text/plain" })),
        }),
      ]);
      return;
    } catch {
      /* fall through to plain text */
    }
  }
  // After an `await`, so Chromium and Firefox accept it; Safari may refuse it because the
  // gesture has ended. The failure is then shown by useCopyToClipboard, never swallowed.
  await navigator.clipboard.writeText(plain);
}

export interface CopyToClipboard {
  copied: boolean;
  failed: boolean;
  copy: (text: string) => Promise<void>;
  copyRich: (html: string, plain: string) => Promise<void>;
}

export function useCopyToClipboard(): CopyToClipboard {
  const [copied, setCopied] = useState(false);
  const [failed, setFailed] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );

  const run = useCallback(async (write: () => Promise<void>) => {
    let ok = false;
    try {
      await write();
      ok = true;
    } catch {
      /* shown below */
    }
    setCopied(ok);
    setFailed(!ok);
    if (!ok) notifyError({ message: COPY_FAILED_COPY, details: null, code: null, status: null });
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      setCopied(false);
      setFailed(false);
    }, COPIED_MS);
  }, []);

  const copy = useCallback((text: string) => run(() => navigator.clipboard.writeText(text)), [run]);
  const copyRich = useCallback((html: string, plain: string) => run(() => writeRich(html, plain)), [run]);

  return { copied, failed, copy, copyRich };
}
