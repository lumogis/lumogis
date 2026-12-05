// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One confirmation dialog (LUM-1016), replacing the two native confirm boxes.
// Use this for new confirmations; existing hand-composed AlertDialogs move over
// when touched. Built on ui/alert-dialog, so it keeps the 500 ms repeat guard.
//
//   const { confirm, dialog } = useConfirm();
//   if (!(await confirm({ title: "Delete this chat?", confirmLabel: "Delete chat" }))) return;
//   …render {dialog} once in the component's JSX…

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";

export interface ConfirmOptions {
  title: string;
  description?: ReactNode;
  /** Names the action ("Delete chat"), never "OK". */
  confirmLabel: string;
  /** Default "Cancel". */
  cancelLabel?: string;
  /** Default true: the confirm button gets the destructive look. */
  destructive?: boolean;
}

export function ConfirmDialog({
  title,
  description,
  confirmLabel,
  cancelLabel = "Cancel",
  destructive = true,
  open,
  onConfirm,
  onCancel,
}: ConfirmOptions & { open: boolean; onConfirm: () => void; onCancel: () => void }): JSX.Element {
  return (
    <AlertDialog open={open} onOpenChange={(next) => (next ? undefined : onCancel())}>
      <AlertDialogContent
        initialFocus={() => document.querySelector<HTMLElement>('[data-slot="alert-dialog-cancel"]')}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          {description ? <AlertDialogDescription render={<div />}>{description}</AlertDialogDescription> : null}
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{cancelLabel}</AlertDialogCancel>
          <AlertDialogAction variant={destructive ? "destructive" : "default"} onClick={onConfirm}>
            {confirmLabel}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

interface Pending {
  options: ConfirmOptions;
  resolve: (ok: boolean) => void;
}

// eslint-disable-next-line react-refresh/only-export-components -- the hook and its dialog travel together
export function useConfirm(): { confirm: (o: ConfirmOptions) => Promise<boolean>; dialog: JSX.Element } {
  const [pending, setPending] = useState<Pending | null>(null);
  const pendingRef = useRef<Pending | null>(null);
  const hostMounted = useRef(false);

  const settle = useCallback((ok: boolean) => {
    const p = pendingRef.current;
    pendingRef.current = null;
    setPending(null);
    p?.resolve(ok);
  }, []);

  const confirm = useCallback((options: ConfirmOptions): Promise<boolean> => {
    if (!hostMounted.current) {
      console.error("useConfirm: render {dialog} once in this component");
      return Promise.resolve(false);
    }
    return new Promise<boolean>((resolve) => {
      // A second confirm while one is open: the first answer is "no".
      pendingRef.current?.resolve(false);
      const next = { options, resolve };
      pendingRef.current = next;
      setPending(next);
    });
  }, []);

  const Host = useRef(function Host({
    state,
    onSettle,
    mounted,
  }: {
    state: Pending | null;
    onSettle: (ok: boolean) => void;
    mounted: { current: boolean };
  }): JSX.Element {
    useLayoutEffect(() => {
      mounted.current = true;
      return () => {
        mounted.current = false;
      };
    }, [mounted]);
    // Keep the last options on screen while the dialog animates closed.
    const last = useRef<ConfirmOptions | null>(null);
    if (state) last.current = state.options;
    const o = last.current ?? { title: "", confirmLabel: "" };
    return (
      <ConfirmDialog
        {...o}
        open={state !== null}
        onConfirm={() => onSettle(true)}
        onCancel={() => onSettle(false)}
      />
    );
  }).current;

  // Unmounting with a question open answers "no" so no promise dangles.
  useEffect(
    () => () => {
      const p = pendingRef.current;
      pendingRef.current = null;
      p?.resolve(false);
    },
    [],
  );

  return { confirm, dialog: <Host state={pending} onSettle={settle} mounted={hostMounted} /> };
}
