// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The phone "Chats" drawer: a left sheet with the chat list in it. Moved out of ChatPage
// unchanged (LUM-1040) so the project page can use the same one.

import { PanelLeft } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";

export interface ChatsDrawerProps {
  open: boolean;
  onOpenChange(open: boolean): void;
  children: ReactNode;
}

export function ChatsDrawer({ open, onOpenChange, children }: ChatsDrawerProps): JSX.Element {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetTrigger
        render={
          <Button
            variant="ghost"
            size="icon-sm"
            className="rounded-full border border-border bg-card shadow-sm"
            aria-label="Chats"
          />
        }
      >
        <PanelLeft aria-hidden="true" />
      </SheetTrigger>
      <SheetContent side="left" className="w-[85%] max-w-xs gap-0 p-0">
        <SheetHeader>
          <SheetTitle>Chats</SheetTitle>
        </SheetHeader>
        {children}
      </SheetContent>
    </Sheet>
  );
}
