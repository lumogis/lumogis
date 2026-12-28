// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 (item 10) — the composer's "+". On a touch screen it opens a bottom sheet titled
// "Add" with Camera, Photos and Files; with a mouse a small menu with Photos and Files (a
// desktop has no camera row). "From your Library" arrives with LUM-1030 through `extraRows`.
//
// The three hidden inputs are ALWAYS mounted, as siblings of the sheet and the menu, never
// inside their content: Base UI unmounts a closed layer's content, and iOS Safari drops the
// `change` event of an input removed from the DOM while its picker was open. A row calls
// `input.click()` synchronously in its own click handler (the user-gesture rule) and the
// layer closes in the same tick.

import { Camera, Check, FileText, Image as ImageIcon, Plus, type LucideIcon } from "lucide-react";
import { useRef, useState, type ChangeEvent, type RefObject } from "react";

import type { IngestLimits } from "../api/chatAttachments";
import {
  ADD_CAMERA,
  ADD_FILES,
  ADD_PHOTOS,
  ADD_SHEET_TITLE,
  ATTACH_BUTTON_LABEL,
} from "../features/chat/attachments/copy";
import { acceptFromLimits } from "../features/chat/attachments/useIngestLimits";
import { Button } from "./ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "./ui/dropdown-menu";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "./ui/sheet";

export interface AddMenuExtraRow {
  key: string;
  label: string;
  icon: LucideIcon;
  onSelect(): void;
  /** LUM-56: a row that is on or off ("Search the web"). Set it, even to false, to make the row a checkbox. */
  checked?: boolean;
  /** A short line under the label, always visible. */
  description?: string;
}

export interface AddMenuProps {
  limits: IngestLimits | null;
  onFiles(files: File[]): void;
  disabled?: boolean;
  /** More rows below Files (LUM-1030: "From your Library"). */
  extraRows?: ReadonlyArray<AddMenuExtraRow>;
}

function isCoarsePointer(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(pointer: coarse)").matches;
}

const ROW =
  "h-auto min-h-[44px] w-full justify-start gap-3 rounded-lg px-3 text-base font-normal [&_svg]:size-5";

export function AddMenu({ limits, onFiles, disabled = false, extraRows = [] }: AddMenuProps): JSX.Element {
  const [sheetOpen, setSheetOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const cameraRef = useRef<HTMLInputElement | null>(null);
  const photosRef = useRef<HTMLInputElement | null>(null);
  const filesRef = useRef<HTMLInputElement | null>(null);

  // `capture` needs an image `accept`; the allowed list (not `image/*`) so the picker itself
  // refuses a format Core cannot read. Before the limits load, `image/*`.
  const imageAccept = acceptFromLimits(limits, { photos: true, only: "images" });
  const pick = (ref: RefObject<HTMLInputElement | null>) => {
    ref.current?.click();
    setSheetOpen(false);
    setMenuOpen(false);
  };
  const onChange = (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    setSheetOpen(false);
    if (files.length > 0) onFiles(files);
  };

  const rows: AddMenuExtraRow[] = [
    { key: "camera", label: ADD_CAMERA, icon: Camera, onSelect: () => pick(cameraRef) },
    { key: "photos", label: ADD_PHOTOS, icon: ImageIcon, onSelect: () => pick(photosRef) },
    { key: "files", label: ADD_FILES, icon: FileText, onSelect: () => pick(filesRef) },
    ...extraRows.map((r) => ({
      ...r,
      onSelect: () => {
        setSheetOpen(false);
        setMenuOpen(false);
        r.onSelect();
      },
    })),
  ];
  const menuRows = rows.filter((r) => r.key !== "camera");

  return (
    <>
      <DropdownMenu
        open={menuOpen}
        onOpenChange={(next) => {
          // A touch screen gets the Add sheet instead of the menu.
          if (next && isCoarsePointer()) {
            setSheetOpen(true);
            return;
          }
          setMenuOpen(next);
        }}
      >
        <DropdownMenuTrigger
          disabled={disabled}
          render={
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="shrink-0"
              aria-label={ATTACH_BUTTON_LABEL}
            />
          }
        >
          <Plus aria-hidden="true" />
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="start" className="min-w-40">
          {menuRows.map((r) => (
            r.checked === undefined ? (
              <DropdownMenuItem key={r.key} onClick={r.onSelect}>
                <r.icon aria-hidden="true" />
                {r.label}
              </DropdownMenuItem>
            ) : (
              <DropdownMenuCheckboxItem
                key={r.key}
                checked={r.checked}
                onClick={r.onSelect}
                data-testid={`add-menu-${r.key}`}
                className="max-w-72 items-start"
              >
                <r.icon aria-hidden="true" className="mt-0.5" />
                <span className="flex flex-col gap-0.5">
                  <span>{r.label}</span>
                  {r.description !== undefined ? (
                    <span className="whitespace-normal text-xs text-muted-foreground">{r.description}</span>
                  ) : null}
                </span>
              </DropdownMenuCheckboxItem>
            )
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
      <Sheet open={sheetOpen} onOpenChange={setSheetOpen}>
        <SheetContent side="bottom" className="gap-0" data-testid="add-sheet">
          <SheetHeader className="pb-2">
            <SheetTitle>{ADD_SHEET_TITLE}</SheetTitle>
          </SheetHeader>
          <div className="flex flex-col gap-1 px-3 pb-2">
            {rows.map((r) => (
              <Button
                key={r.key}
                type="button"
                variant="ghost"
                className={r.description !== undefined ? `${ROW} py-2` : ROW}
                onClick={r.onSelect}
                data-testid={r.checked === undefined ? undefined : `add-menu-${r.key}`}
                // A sheet is not a menu, so a checked row there is a switch, not a menu checkbox.
                role={r.checked === undefined ? undefined : "switch"}
                aria-checked={r.checked}
              >
                <r.icon aria-hidden="true" />
                <span className="flex flex-1 flex-col items-start gap-0.5 text-left">
                  <span>{r.label}</span>
                  {r.description !== undefined ? (
                    <span className="whitespace-normal text-xs text-muted-foreground">{r.description}</span>
                  ) : null}
                </span>
                {r.checked === true ? <Check aria-hidden="true" data-testid="add-menu-check" /> : null}
              </Button>
            ))}
          </div>
        </SheetContent>
      </Sheet>
      {/* Always mounted, outside the layers (see the header). */}
      <input
        ref={cameraRef}
        type="file"
        accept={imageAccept ?? "image/*"}
        capture="environment"
        className="sr-only"
        tabIndex={-1}
        aria-hidden="true"
        data-testid="chat-attach-camera-input"
        onChange={onChange}
      />
      <input
        ref={photosRef}
        type="file"
        multiple
        accept={imageAccept ?? "image/*"}
        className="sr-only"
        tabIndex={-1}
        aria-hidden="true"
        data-testid="chat-attach-photos-input"
        onChange={onChange}
      />
      {/* Files: documents and photos, as before LUM-1048. No `capture`: the phone offers its own. */}
      <input
        ref={filesRef}
        type="file"
        multiple
        accept={acceptFromLimits(limits, { photos: true })}
        className="sr-only"
        tabIndex={-1}
        aria-hidden="true"
        data-testid="chat-attach-input"
        onChange={onChange}
      />
    </>
  );
}
