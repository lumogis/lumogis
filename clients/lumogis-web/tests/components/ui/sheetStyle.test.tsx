// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1048 — the one sheet style lives in the primitives: a grabber on bottom sheets,
// a named round X on the left, a centred header, an optional right-hand action, no X on
// an alert dialog, and every popup inside `.lumogis-layer-viewport` (the visible screen).
// jsdom has no layout: positions are asserted by class, the real geometry by
// tests/e2e/sheets.spec.ts.

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../../src/components/ui/alert-dialog";
import {
  Dialog,
  DialogAction,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "../../../src/components/ui/dialog";
import {
  Sheet,
  SheetAction,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "../../../src/components/ui/sheet";

function viewportOf(el: HTMLElement): HTMLElement | null {
  return el.closest(".lumogis-layer-viewport");
}

describe("ui/sheet", () => {
  it("a bottom sheet has a grabber, a round Close on the left and sits in the layer viewport", () => {
    render(
      <Sheet open>
        <SheetContent side="bottom">
          <SheetHeader>
            <SheetTitle>Add</SheetTitle>
          </SheetHeader>
        </SheetContent>
      </Sheet>,
    );
    const dialog = screen.getByRole("dialog", { name: "Add" });
    const grabber = dialog.querySelector("[data-slot=sheet-grabber]");
    expect(grabber).not.toBeNull();
    expect(grabber).toHaveAttribute("aria-hidden", "true");
    expect(dialog.firstElementChild).toBe(grabber);
    const close = screen.getByRole("button", { name: "Close" });
    expect(close.className).toMatch(/\bleft-3\b/);
    expect(close.className).toMatch(/\brounded-full\b/);
    expect(dialog.className).not.toMatch(/(^|\s)fixed(\s|$)/);
    expect(viewportOf(dialog)).not.toBeNull();
    expect(viewportOf(dialog)).toHaveAttribute("data-side", "bottom");
  });

  it("a left sheet has no grabber", () => {
    render(
      <Sheet open>
        <SheetContent side="left">
          <SheetTitle>Chats</SheetTitle>
        </SheetContent>
      </Sheet>,
    );
    const dialog = screen.getByRole("dialog", { name: "Chats" });
    expect(dialog.querySelector("[data-slot=sheet-grabber]")).toBeNull();
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
  });

  it("the header is centred and SheetAction sits on the right", () => {
    render(
      <Sheet open>
        <SheetContent side="left">
          <SheetHeader data-testid="hdr">
            <SheetTitle>Chats</SheetTitle>
          </SheetHeader>
          <SheetAction data-testid="act">
            <button type="button">Search</button>
          </SheetAction>
        </SheetContent>
      </Sheet>,
    );
    expect(screen.getByTestId("hdr").className).toMatch(/\btext-center\b/);
    expect(screen.getByTestId("act").className).toMatch(/\bright-3\b/);
    expect(screen.getByRole("button", { name: "Search" })).toBeInTheDocument();
  });

  it("Escape closes a sheet", async () => {
    function Harness() {
      return (
        <Sheet defaultOpen>
          <SheetContent side="bottom">
            <SheetTitle>More</SheetTitle>
          </SheetContent>
        </Sheet>
      );
    }
    render(<Harness />);
    const dialog = screen.getByRole("dialog", { name: "More" });
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "More" })).toBeNull());
  });

  it("showCloseButton={false} renders no X", () => {
    render(
      <Sheet open>
        <SheetContent side="bottom" showCloseButton={false}>
          <SheetTitle>Plain</SheetTitle>
        </SheetContent>
      </Sheet>,
    );
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
  });
});

describe("ui/dialog", () => {
  it("has a Close button (left on a phone, right at sm+), a phone grabber and the layer viewport", () => {
    render(
      <Dialog open>
        <DialogContent>
          <DialogHeader data-testid="hdr">
            <DialogTitle>Share with household</DialogTitle>
          </DialogHeader>
          <DialogAction data-testid="act" />
        </DialogContent>
      </Dialog>,
    );
    const dialog = screen.getByRole("dialog", { name: "Share with household" });
    const close = screen.getByRole("button", { name: "Close" });
    expect(close.className).toMatch(/max-sm:left-3/);
    expect(close.className).toMatch(/\bright-2\b/);
    const grabber = dialog.querySelector("[data-slot=sheet-grabber]");
    expect(grabber?.className).toMatch(/\bsm:hidden\b/);
    expect(dialog.className).not.toMatch(/top-1\/2|-translate-x-1\/2|(^|\s)fixed(\s|$)/);
    expect(dialog.className).toMatch(/\brelative\b/);
    expect(viewportOf(dialog)?.className).toMatch(/sm:items-center/);
    expect(screen.getByTestId("hdr").className).toMatch(/max-sm:text-center/);
    expect(screen.getByTestId("act").className).toMatch(/\bright-3\b/);
  });

  it("showCloseButton={false} renders no X", () => {
    render(
      <Dialog open>
        <DialogContent showCloseButton={false}>
          <DialogTitle>Token</DialogTitle>
        </DialogContent>
      </Dialog>,
    );
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
  });

  it("Escape closes a dialog", async () => {
    render(
      <Dialog defaultOpen>
        <DialogContent>
          <DialogTitle>Invite member</DialogTitle>
        </DialogContent>
      </Dialog>,
    );
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

describe("ui/alert-dialog", () => {
  it("has no X; Cancel is its close; the phone footer stacks full-width buttons", async () => {
    render(
      <AlertDialog defaultOpen>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this chat?</AlertDialogTitle>
          </AlertDialogHeader>
          <AlertDialogFooter data-testid="ftr">
            <AlertDialogCancel>Cancel</AlertDialogCancel>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>,
    );
    const dialog = screen.getByRole("alertdialog", { name: "Delete this chat?" });
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    expect(viewportOf(dialog)).not.toBeNull();
    expect(dialog.querySelector("[data-slot=sheet-grabber]")).not.toBeNull();
    expect(screen.getByTestId("ftr").className).toMatch(/max-sm:\*:w-full/);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  });
});
